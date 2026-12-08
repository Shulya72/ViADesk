"""
Сколько места занято на сервере и чем (только ЧТЕНИЕ — ничего не меняет и не удаляет).

Хранилище картинок: файлы из таблицы images (готовые картинки) и что реально лежит в бакете (части
img/<имя>/<n>). Каждая картинка проверяется: на неё ссылается живой предмет какой-нибудь доски
(картинка — поле file, таблица — листы плана f и pdf), только журнал за 30 дней или ничего.
База YDB: размер таблиц против предела базы.

Репозиторий публичный: в журнал идут только цифры. Ни названий досок, ни имён файлов, ни ключей.
Окружение: YDB_ENDPOINT, YDB_DATABASE, BUCKET, IAM_TOKEN (токен робота), DB_LIMIT (байт).
"""
import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict

import ydb

MB = 1 << 20
REF_KINDS = ("image", "table")
# Читать предметы и журнал досок целиком — только если это недорого (1 RU за 4 КБ прочитанного).
MAX_SCAN_BYTES = 400 * MB
UTF8 = {"$b": ydb.PrimitiveType.Utf8}


def mb(n):
    return "%.1f МБ" % (n / MB)


def kind_of(name):
    n = name.lower()
    if n.endswith(".pdf"):
        return "PDF чертежей"
    if n.endswith((".jpg", ".jpeg")):
        return "JPEG"
    if n.endswith(".png"):
        return "PNG"
    if n.endswith(".webp"):
        return "WEBP"
    return "другое"


def txt(v):
    return v.decode() if isinstance(v, bytes) else v


def scan(driver, text, types=None, params=None):
    """Строки запроса без предела в 1000 (scan query), с повтором при перегрузке."""
    q = ydb.ScanQuery(text, types or {})
    for attempt in range(8):
        try:
            rows = []
            for part in driver.table_client.scan_query(q, params or {}):
                rows.extend(part.result_set.rows)
            return rows
        except (ydb.Overloaded, ydb.Unavailable, ydb.Aborted) as e:
            wait = 5 * (attempt + 1)
            print("  база занята (%s) — жду %d с" % (type(e).__name__, wait))
            time.sleep(wait)
    raise RuntimeError("База всё время занята")


def files_of(kind, body):
    try:
        j = json.loads(body)
    except ValueError:
        return []
    out = []
    if kind == "image":
        f = j.get("file")
        if isinstance(f, str) and f:
            out.append(("картинка на доске", f))
    elif kind == "table":
        for s in j.get("sheets") or []:
            if not isinstance(s, dict):
                continue
            if isinstance(s.get("f"), str) and s["f"]:
                out.append(("лист плана", s["f"]))
            if isinstance(s.get("pdf"), str) and s["pdf"]:
                out.append(("PDF листа плана", s["pdf"]))
    return out


def bucket_objects(bucket, token):
    """Все объекты бакета: ключ → размер (ListObjectsV2 по IAM-токену)."""
    out = {}
    token_next = None
    ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
    while True:
        q = {"list-type": "2", "max-keys": "1000"}
        if token_next:
            q["continuation-token"] = token_next
        req = urllib.request.Request("https://storage.yandexcloud.net/%s?%s" % (bucket, urllib.parse.urlencode(q)))
        req.add_header("Authorization", "Bearer " + token)
        with urllib.request.urlopen(req, timeout=30) as r:
            root = ET.fromstring(r.read())
        for c in root.findall(ns + "Contents"):
            out[c.find(ns + "Key").text] = int(c.find(ns + "Size").text)
        if (root.findtext(ns + "IsTruncated") or "false") != "true":
            return out
        token_next = root.findtext(ns + "NextContinuationToken")


def file_hash(bucket, token, name, parts):
    """SHA-256 содержимого картинки (части по порядку) — только чтение."""
    h = hashlib.sha256()
    for i in range(parts):
        req = urllib.request.Request("https://storage.yandexcloud.net/%s/%s" % (bucket, urllib.parse.quote("img/%s/%d" % (name, i))))
        req.add_header("Authorization", "Bearer " + token)
        with urllib.request.urlopen(req, timeout=60) as r:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                h.update(chunk)
    return h.hexdigest()


def main():
    creds = ydb.AccessTokenCredentials(os.environ["IAM_TOKEN"])
    driver = ydb.Driver(endpoint=os.environ["YDB_ENDPOINT"], database=os.environ["YDB_DATABASE"], credentials=creds)
    driver.wait(timeout=30, fail_fast=True)

    # 1. База: размер таблиц.
    print("== База YDB ==")
    stats = scan(driver, "SELECT Path, SUM(DataSize) AS size, SUM(RowCount) AS n FROM `.sys/partition_stats` GROUP BY Path;")
    sizes = {}
    total = 0
    for r in stats:
        path = txt(r.Path)
        name = path.rsplit("/", 1)[-1] if "/indexImplTable" not in path else path.split("/")[-3] + " (индекс)"
        sizes[name] = sizes.get(name, 0) + (r.size or 0)
        total += r.size or 0
        print("  %-22s %10s, строк %d" % (name, mb(r.size or 0), r.n or 0))
    limit = int(os.environ.get("DB_LIMIT") or 0)
    print("  Всего в базе: %s%s" % (mb(total), (" из %s (%.0f %%)" % (mb(limit), 100.0 * total / limit)) if limit else ""))

    # 2. Доски.
    boards = scan(driver, "SELECT board_id, n_objects, seq, created, updated FROM boards;")
    print("\n== Досок на сервере: %d ==" % len(boards))

    # 3. Картинки (готовые).
    # С 0.32.6 одинаковый файл хранится один раз: у копии blob — имя файла, где лежат её части; места копия не занимает.
    try:
        images = scan(driver, "SELECT name, board_id, parts, bytes, created, blob FROM images;")
    except Exception:  # сервер до 0.32.6 — колонки blob ещё нет
        images = scan(driver, "SELECT name, board_id, parts, bytes, created FROM images;")
    img = {}
    for r in images:
        name = txt(r.name)
        bid = txt(r.board_id)
        blob = txt(getattr(r, "blob", None) or "")
        img[name] = {"board": bid, "parts": r.parts, "bytes": r.bytes or 0, "created": r.created or 0,
                     "blob": blob, "space": 0 if blob else (r.bytes or 0)}
    img_total = sum(v["space"] for v in img.values())
    copies = {f: v for f, v in img.items() if v["blob"]}
    print("\n== Хранилище картинок ==")
    print("  Готовых картинок: %d, занято %s (сервер не принимает новые сверх 900 МБ)" % (len(img), mb(img_total)))
    if copies:
        print("  Из них копий одинаковых файлов (места не занимают): %d, без этого было бы %s" % (
            len(copies), mb(img_total + sum(v["bytes"] for v in copies.values()))))

    # 4. Что реально лежит в бакете.
    objs = bucket_objects(os.environ["BUCKET"], os.environ["IAM_TOKEN"])
    by_file = defaultdict(int)
    other = 0
    for k, size in objs.items():
        if k.startswith("img/") and k.count("/") == 2:
            by_file[k.split("/")[1]] += size
        else:
            other += size
    in_bucket = sum(objs.values())
    unfinished = {f: s for f, s in by_file.items() if f not in img}
    print("  В бакете файлов-частей: %d, вместе %s" % (len(objs), mb(in_bucket)))
    print("  Недокачанные (части без готовой картинки): %d, %s" % (len(unfinished), mb(sum(unfinished.values()))))
    if other:
        print("  Прочее в бакете: %s" % mb(other))
    missing = [f for f, v in img.items() if not v["blob"] and f not in by_file]
    if missing:
        print("  Картинок в таблице, но без частей в бакете: %d" % len(missing))
    broken = [f for f, v in copies.items() if v["blob"] not in by_file]
    print("  Копии, у которых нет исходного файла: %d" % len(broken))

    # 5. Кто на что ссылается: живые предметы досок, журнал.
    live = defaultdict(set)          # имя → как используется
    live_board = defaultdict(set)    # имя → номера досок
    hist = set()
    order = sorted(boards, key=lambda r: -sum(v["space"] for v in img.values()
                                                 if v["board"] == (txt(r.board_id))))
    label = {}
    obj_bytes = sizes.get("objects", 0)
    hist_bytes = sizes.get("history", 0)
    read_objects = obj_bytes <= MAX_SCAN_BYTES
    read_history = hist_bytes <= MAX_SCAN_BYTES
    if not read_objects:
        print("\n  Предметы досок не читаю: таблица большая (%s) — дорого" % mb(obj_bytes))
    for i, r in enumerate(order, 1):
        bid = txt(r.board_id)
        label[bid] = i
        if read_objects:
            for row in scan(driver, """
                    DECLARE $b AS Utf8;
                    SELECT kind, body FROM objects WHERE board_id = $b AND kind IN ("image", "table") AND deleted = false;""",
                    UTF8, {"$b": bid}):
                kind = txt(row.kind)
                body = txt(row.body)
                for how, f in files_of(kind, body):
                    live[f].add(how)
                    live_board[f].add(i)
        if read_history:
            try:
                for row in scan(driver, """
                        DECLARE $b AS Utf8;
                        SELECT kind, body FROM history WHERE board_id = $b AND kind IN ("image", "table");""",
                        UTF8, {"$b": bid}):
                    kind = txt(row.kind)
                    body = txt(row.body)
                    for _, f in files_of(kind, body):
                        hist.add(f)
            except Exception as e:  # журнала может не быть
                print("  журнал доски %d не прочитан: %s" % (i, type(e).__name__))
                read_history = False

    print("\n== Доски (по месту, которое заняли их картинки) ==")
    day = lambda ms: time.strftime("%d.%m.%Y", time.gmtime((ms or 0) / 1000))
    for r in order:
        bid = txt(r.board_id)
        mine = [v for v in img.values() if v["board"] == bid]
        print("  Доска %d: предметов %d, правок %d, заведена %s, последняя правка %s — загрузила картинок %d, %s" % (
            label[bid], r.n_objects or 0, r.seq or 0, day(r.created), day(r.updated), len(mine),
            mb(sum(v["space"] for v in mine))))
    lost = [v for v in img.values() if v["board"] not in label]
    if lost:
        print("  Картинки досок, которых уже нет: %d, %s" % (len(lost), mb(sum(v["space"] for v in lost))))

    if read_objects:
        used = {f: v for f, v in img.items() if f in live}
        only_hist = {f: v for f, v in img.items() if f not in live and f in hist}
        unused = {f: v for f, v in img.items() if f not in live and f not in hist}
        print("\n== Используются ли картинки ==")
        print("  На досках сейчас: %d, %s" % (len(used), mb(sum(v["space"] for v in used.values()))))
        how = defaultdict(lambda: [0, 0])
        for f, v in used.items():
            k = sorted(live[f])[0]
            how[k][0] += 1
            how[k][1] += v["space"]
        for k, (n, b) in sorted(how.items(), key=lambda x: -x[1][1]):
            print("    %-20s %4d шт., %s" % (k, n, mb(b)))
        shared = [f for f in used if len(live_board[f]) > 1]
        if shared:
            print("    из них на нескольких досках сразу: %d" % len(shared))
        if read_history:
            print("  Убраны с досок, но есть в журнале (30 дней, можно вернуть): %d, %s" % (
                len(only_hist), mb(sum(v["space"] for v in only_hist.values()))))
            print("  Не нужны ни одной доске и не в журнале: %d, %s" % (
                len(unused), mb(sum(v["space"] for v in unused.values()))))
        else:
            print("  Не на досках (журнал не читал): %d, %s" % (
                len(only_hist) + len(unused), mb(sum(v["space"] for v in list(only_hist.values()) + list(unused.values())))))
        refs_missing = [f for f in live if f not in img]
        if refs_missing:
            print("  На досках, но на сервер не загружены: %d" % len(refs_missing))

        print("\n== По видам файлов ==")
        tk = defaultdict(lambda: [0, 0, 0, 0])
        for f, v in img.items():
            t = tk[kind_of(f)]
            if f in live:
                t[0] += 1; t[1] += v["space"]
            else:
                t[2] += 1; t[3] += v["space"]
        for k, (n1, b1, n2, b2) in sorted(tk.items(), key=lambda x: -(x[1][1] + x[1][3])):
            print("  %-14s на досках %4d шт. %10s · не на досках %4d шт. %10s" % (k, n1, mb(b1), n2, mb(b2)))

        print("\n== Самые большие файлы ==")
        for f, v in sorted(((f, v) for f, v in img.items() if not v["blob"]), key=lambda x: -x[1]["bytes"])[:20]:
            state = ", ".join(sorted(live[f])) if f in live else ("в журнале" if f in hist else "не нужен")
            print("  %8s  %-12s доска %s  %s" % (mb(v["bytes"]), kind_of(f), label.get(v["board"], "—"), state))

        print("\n== Размеры файлов на досках ==")
        steps = [1, 2, 3, 5, 10, 20, 50, 1000]
        cnt = defaultdict(lambda: [0, 0])
        for f, v in used.items():
            for s in steps:
                if v["bytes"] <= s * MB:
                    cnt[s][0] += 1; cnt[s][1] += v["bytes"]
                    break
        prev = 0
        for s in steps:
            n, b = cnt[s]
            if n:
                print("  от %d до %d МБ: %4d шт., вместе %s" % (prev, s, n, mb(b)))
            prev = s

    # 6. Одинаковые по содержимому файлы (под разными именами).
    print("\n== Одинаковые файлы под разными именами (кроме уже убранных копий) ==")
    groups = defaultdict(list)
    for f, v in img.items():
        if not v["blob"] and f in by_file:
            groups[file_hash(os.environ["BUCKET"], os.environ["IAM_TOKEN"], f, v["parts"])].append(f)
    once = sum(img[fs[0]]["bytes"] for fs in groups.values())
    print("  Файлов %d, разных по содержимому %d" % (sum(len(fs) for fs in groups.values()), len(groups)))
    print("  Если хранить каждый файл один раз: %s вместо %s" % (mb(once), mb(img_total)))
    for k in sorted(set(kind_of(f) for f in img)):
        fs_all = [fs for fs in groups.values() if kind_of(fs[0]) == k]
        n = sum(len(fs) for fs in fs_all)
        print("  %-14s файлов %4d, разных %4d: %10s → %s" % (k, n, len(fs_all), mb(sum(img[f]["bytes"] for fs in fs_all for f in fs)),
                                                        mb(sum(img[fs[0]]["bytes"] for fs in fs_all))))
    print("  Больше всего копий:")
    for fs in sorted(groups.values(), key=lambda fs: -img[fs[0]]["bytes"] * (len(fs) - 1))[:12]:
        if len(fs) < 2:
            break
        boards_of = sorted(set(label.get(img[f]["board"], 0) for f in fs))
        used_n = sum(1 for f in fs if f in live)
        print("    %8s × %2d копий (%s), на досках %d, доски %s" % (mb(img[fs[0]]["bytes"]), len(fs), kind_of(fs[0]),
                                                                 used_n, ", ".join(str(b) for b in boards_of)))
    driver.stop()


if __name__ == "__main__":
    sys.exit(main())
