"""
Разовая уборка хранилища картинок (0.32.6): одинаковые по содержимому файлы под разными именами — один раз.

Владимир, 08.12.2026: «в хранилище картинок нет места». Причина: один PDF-альбом чертежей, поставленный под
многие таблицы, хранился копией под каждой (13 копий по 25 МБ и т. п.): 899 МБ, из них разных файлов — 247 МБ.

Что делает: читает каждый файл из хранилища и считает SHA-256. В группе одинаковых остаётся самый ранний файл,
у остальных имён в таблице images ставится blob = его имя (сервер 0.32.6 отдаёт их части оттуда), потом части
копий удаляются из хранилища. Все имена остаются, на досках ничего не меняется, у коллег всё скачивается как
раньше. Всем файлам записывается sha — дальше такие копии не загружаются вовсе.

По умолчанию — только показать (APPLY не «yes»). Убирать — только если сервер уже понимает копии (в images есть
колонка blob — её добавляет сервер 0.32.6 при запуске). В журнал — только цифры.
Окружение: YDB_ENDPOINT, YDB_DATABASE, BUCKET, IAM_TOKEN, APPLY.
"""
import os
import sys
import urllib.parse
import urllib.request
from collections import defaultdict

import ydb

from usage import bucket_objects, file_hash, mb, scan, txt

Q_MARK = """
DECLARE $rows AS List<Struct<name: Utf8, sha: Utf8, blob: Utf8>>;
UPDATE images ON SELECT * FROM AS_TABLE($rows);
"""


def delete_part(bucket, token, key):
    req = urllib.request.Request("https://storage.yandexcloud.net/%s/%s" % (bucket, urllib.parse.quote(key)), method="DELETE")
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=60) as r:
        r.read()


def main():
    apply = os.environ.get("APPLY", "") == "yes"
    bucket, token = os.environ["BUCKET"], os.environ["IAM_TOKEN"]
    driver = ydb.Driver(endpoint=os.environ["YDB_ENDPOINT"], database=os.environ["YDB_DATABASE"],
                        credentials=ydb.AccessTokenCredentials(token))
    driver.wait(timeout=30, fail_fast=True)
    pool = ydb.SessionPool(driver, size=2)

    cols = pool.retry_operation_sync(
        lambda s: [c.name for c in s.describe_table("%s/images" % os.environ["YDB_DATABASE"]).columns])
    ready = "blob" in cols and "sha" in cols
    print("Сервер понимает копии (колонки sha и blob): %s" % ("да" if ready else "нет"))
    if apply and not ready:
        print("::error::Сначала выложить сервер 0.32.6 (он добавит колонки при запуске), потом убирать копии")
        return 1

    if ready:
        rows = scan(driver, "SELECT name, parts, bytes, created, blob, sha FROM images;")
    else:
        rows = scan(driver, "SELECT name, parts, bytes, created FROM images;")
    objs = bucket_objects(bucket, token)
    have = defaultdict(int)
    for k in objs:
        if k.startswith("img/") and k.count("/") == 2:
            have[k.split("/")[1]] += 1

    phys = []
    for r in rows:
        if ready and txt(r.blob):
            continue
        name = txt(r.name)
        if have.get(name, 0) != r.parts:
            print("  пропускаю файл: частей в хранилище %d, а должно быть %d" % (have.get(name, 0), r.parts))
            continue
        phys.append({"name": name, "parts": r.parts, "bytes": r.bytes or 0, "created": r.created or 0,
                     "sha": txt(r.sha) if ready else ""})
    print("Файлов в хранилище: %d, %s" % (len(phys), mb(sum(p["bytes"] for p in phys))))

    groups = defaultdict(list)
    for p in phys:
        p["sha"] = file_hash(bucket, token, p["name"], p["parts"])
        groups[p["sha"]].append(p)
    copies = []
    mark = []
    for sha, ps in groups.items():
        ps.sort(key=lambda p: (p["created"], p["name"]))
        keep = ps[0]
        mark.append({"name": keep["name"], "sha": sha, "blob": ""})
        for p in ps[1:]:
            if p["bytes"] != keep["bytes"]:
                continue
            copies.append((p, keep))
            mark.append({"name": p["name"], "sha": sha, "blob": keep["name"]})
    freed = sum(p["bytes"] for p, _ in copies)
    print("Разных по содержимому: %d. Копий: %d — освободится %s, останется %s" % (
        len(groups), len(copies), mb(freed), mb(sum(p["bytes"] for p in phys) - freed)))
    if not apply:
        print("Только показ: ничего не изменено (для уборки — запуск с «да»)")
        driver.stop()
        return 0

    # Сначала таблица (копии начинают читаться из оставшегося файла), потом удаление частей копий.
    def write(s, chunk):
        s.transaction(ydb.SerializableReadWrite()).execute(s.prepare(Q_MARK), {"$rows": chunk}, commit_tx=True)
    for i in range(0, len(mark), 200):
        chunk = mark[i:i + 200]
        pool.retry_operation_sync(lambda s: write(s, chunk))
    print("Таблица картинок обновлена: %d строк" % len(mark))
    gone = 0
    for p, _ in copies:
        for i in range(p["parts"]):
            delete_part(bucket, token, "img/%s/%d" % (p["name"], i))
        gone += 1
    print("Удалены копии: %d файлов, освобождено %s" % (gone, mb(freed)))
    driver.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
