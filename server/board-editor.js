"use strict";

const editorFeedback = '<div id="objectFeedback" role="status"></div>';

function editorForm(title, fields, submit, label = "Сохранить") {
  openModal(title, '<form id="boardEditorForm" class="board-editor-form">' + fields + editorFeedback + '</form>', [
    ["Отмена", closeModal],
    [label, () => $("boardEditorForm").requestSubmit(), true]
  ]);
  const form = $("boardEditorForm");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (form.inProgress || !B.edit) return;
    form.inProgress = true;
    const buttons = [...$("mButtons").querySelectorAll("button")];
    for (const button of buttons) button.disabled = true;
    try {
      await submit(new FormData(form));
    } catch (error) {
      if (form.isConnected) editMessage(error.message);
    } finally {
      form.inProgress = false;
      for (const button of buttons) button.disabled = false;
    }
  });
}

function inputField(label, name, value = "", options = "") {
  return `<label>${esc(label)}<input name="${name}" value="${esc(value)}" maxlength="200" ${options}></label>`;
}

function selectField(label, name, options, value) {
  return `<label for="boardField-${name}">${esc(label)}</label><select id="boardField-${name}" name="${name}">${options.map(([key, text]) =>
    `<option value="${esc(key)}"${value === key ? " selected" : ""}>${esc(text)}</option>`).join("")}</select>`;
}

function editorChoice(title, entries, create) {
  const html = '<div class="board-editor-list">' + entries.map((entry, index) =>
    `<button type="button" data-index="${index}">${esc(entry.label)}</button>`).join("") + '</div>';
  openModal(title, html, [["Закрыть", closeModal], ["Создать", create, true]]);
  for (const button of $("mBody").querySelectorAll("[data-index]")) button.onclick = entries[Number(button.dataset.index)].open;
}

function editorActionButtons(actions) {
  const row = document.createElement("div");
  row.className = "board-editor-actions";
  for (const [label, run] of actions) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.onclick = () => { if (!$("boardEditorForm")?.inProgress) run(); };
    row.appendChild(button);
  }
  $("mBody").appendChild(row);
}

function editorToday() { return new Date().toLocaleDateString("sv-SE"); }

function editorPlacement() {
  const scales = [...B.tables, ...B.vedoms].map((item) => item.scale || 1).sort((a, b) => a - b);
  const scale = scales[Math.floor(scales.length / 2)] || 1;
  const x = cam.x + 36 / cam.z;
  let y = cam.y + 36 / cam.z;
  const boxes = [...B.tables.map(tableBox), ...B.vedoms.map(vedomBox),
    ...B.images.map((img) => ({ l: img.x, t: img.y, r: img.x + img.w, b: img.y + img.h }))];
  for (const box of boxes.sort((a, b) => a.t - b.t)) {
    if (box.r > x && box.l < x + 900 * scale && box.b > y && box.t <= y) y = box.b + 40 * scale;
  }
  return { x, y, scale };
}

function changeFor(kind, existing, data) { return { kind, base: existing, data }; }

function confirmEditorDelete(title, base, related = [], events = []) {
  openModal(title, editorFeedback, [["Отмена", closeModal], ["Удалить", async () => {
    if (await saveObject(base, base.k, null, events, related)) closeModal();
  }, true]]);
}

$("tablesEditor").onclick = () => editorChoice("Таблицы и планы", B.tables.map((table) => ({
  label: fullTitle(table) || "Без шифра", open: () => tableEditor(B.objs.get(table.id))
})), () => tableEditor(null));

function tableEditor(base) {
  const table = base?.d || { ...editorPlacement(), kind: "custom", title: "" };
  const kinds = [["custom", "Пустая таблица"], ...Object.entries(KINDS).map(([key, value]) => [key, value.section + " · " + value.name])];
  const fields = inputField("Шифр или название", "title", table.title, "required") +
    (base ? "" : selectField("Вид", "kind", kinds, table.kind));
  editorForm(base ? "Таблица ИД" : "Новая таблица ИД", fields, async (values) => {
    const title = String(values.get("title")).trim();
    if (!title) throw new Error("Укажите шифр или название таблицы");
    const data = { ...fieldData(table), title };
    if (!base) data.kind = values.get("kind");
    if (await saveObject(base, "table", data)) closeModal();
  });
  if (!base) return;
  editorActionButtons([
    ["+ строка", () => newTableRow(base)],
    ...(nextRowTitle(tCols(table)) ? [[tLayout(table).nextLabel, () => newTableRow(base, true)]] : []),
    ["Правка нескольких строк", () => bulkRowsEditor(base)],
    ["Проект", () => projectVolumeEditor(base)],
    ["Столбцы", () => editTableColumns(base)],
    ["Положение и размер", () => positionEditor(base)],
    ["Листы плана", () => sheetEditor(base)],
    ["Показать на доске", () => { closeModal(); const box = tableBox(table); fitRect(box.l, box.t, box.r, box.b); }],
    ["Удалить таблицу", () => {
      const records = new Set(B.recs.filter((row) => row.t === table.id).map((row) => row.id));
      const related = [...B.objs.values()].filter((item) => (item.k === "rec" || item.k === "zone") && item.d.t === table.id ||
        item.k === "event" && records.has(item.d.r)).map((item) => changeFor(item.k, item, null));
      confirmEditorDelete("Удалить таблицу, её строки и разметку?", base, related);
    }]
  ]);
}

const standardTableWorks = ["Опалубка", "Армирование", "Бетон", "Разработка", "Обратная засыпка", "Кладка", "Монтаж"];

function nextTableAddress(value) {
  const range = value.trim().match(/^(\D*?)(\d+)(\s*[-–—]\s*)(\D*?)(\d+)(\D*)$/);
  if (range) {
    const [, first, , separator, second, last, tail] = range;
    return first + last + separator + second + String(BigInt(last) + 1n).padStart(last.length, "0") + tail;
  }
  return value.replace(/\d+(?:\.\d+)?/, (number) => String(BigInt(number.split(".")[0]) + 1n));
}

function rowSuggestions(key, limit) {
  const counts = new Map();
  for (const row of B.recs) {
    const value = recVal(row, key).trim();
    if (value) counts.set(value, (counts.get(value) || 0) + 1);
  }
  if (key === "work") for (const work of standardTableWorks) if (!counts.has(work)) counts.set(work, 0);
  return [...counts].sort(([a, n], [b, m]) => m - n || (a < b ? -1 : a > b ? 1 : 0)).slice(0, limit).map(([value]) => value);
}

function openTableActionAt(x, y) {
  if (!B.edit || savingEdit) return false;
  for (const table of [...B.tables].reverse()) {
    const { x: left, y: top, scale = 1 } = tablePlacement(table);
    const u = (x - left) / scale, v = (y - top) / scale;
    if (u < 0 || v < 0) continue;
    const layout = tLayout(table);
    if (u >= layout.w || v >= layout.h) continue;
    const base = B.objs.get(table.id);
    const footer = layout.volTop + layout.volH;
    const row = layout.rows[Math.floor((v - TF.T - layout.headH) / TF.R)];
    const addressIndex = layout.cols.findIndex((column) => column.k === "zah");
    if (row?.z && layout.plan && addressIndex >= 0 && u >= layout.colX[addressIndex] &&
        u < Math.min(layout.colX[addressIndex] + TF.P + 26, layout.colX[addressIndex + 1])) {
      startTableZone(base, row);
      return true;
    }
    const columnIndex = layout.colX.findIndex((right) => right > u) - 1;
    const cell = layout.cols[columnIndex];
    if (row && cell && isVolK(cell.k)) {
      factVolumeEditor(B.objs.get(row.id), cell);
      return true;
    }
    if (layout.vol && v >= layout.volTop && v < footer) {
      openProjectAt(base, layout, u, v - layout.volTop);
      return true;
    }
    if (layout.plan && v >= layout.plan.top && v < layout.plan.top + PF.HEAD) {
      const action = layout.plan.actions.find(({ start, end }) => u >= start - 4 && u <= end + 4);
      if (action?.id === "color") planColorMenu(base);
      else if (action?.id === "sheet") planAddSheet(base);
      else if (action?.id === "elements") elementsMenu(base, curSheet(table));
      else if (action?.id === "outline") outlineZoneMenu(base, curSheet(table));
      else sheetEditor(base);
      return true;
    }
    if (!layout.rows.length && v >= layout.volTop - TF.R && v < layout.volTop) {
      newTableRow(base);
      return true;
    }
    if (v < footer || v >= footer + TF.F || TF.FONT * scale * cam.z < 4) return false;
    if (u >= layout.planSplit) planAddSheet(base);
    else newTableRow(base, Boolean(layout.nextLabel && u >= layout.addSplit));
    return true;
  }
  return false;
}

function newTableRow(base, next = false) {
  const table = base.d, rows = tRows(table), cols = tCols(table);
  const last = rows.reduce((record, row) => !record || row.o > record.o || (row.o === record.o && row.id > record.id) ? row : record, null);
  const columnName = (key) => colTitle(tAllCols(table).find((column) => column.k === key) || { k: key });
  const address = new Map(cols.filter((column) => ["uch", "zah", "con"].includes(column.k)).map((column) => [column.k, column]));
  const fields = [
    ["uch", next && !address.has("zah") ? nextTableAddress(last?.u || "") : last?.u || "", "например: LM1 или ДК1–ДК2"],
    ["zah", next ? nextTableAddress(last?.z || "") : "", "например: 7 или Лоток №2"],
    ["con", last?.c || "", "например: LM1, МП2"]
  ].filter(([key]) => address.has(key));
  const kindWorks = tKind(table)?.works || [];
  const allWorks = [...new Set([...(String(table.kind).startsWith("u:") && kindWorks.length ? [] : standardTableWorks),
    ...kindWorks, ...rowSuggestions("work", 12)])];
  const previousWorks = last ? (last.u || last.z || last.c ?
    rows.filter((row) => (row.u || "") === (last.u || "") && (row.z || "") === (last.z || "") && (row.c || "") === (last.c || "")).map((row) => row.w) :
    [last.w]).filter(Boolean) : [];
  const lastWorks = [...new Set(previousWorks)];
  const tableWorks = tKind(table) ? kindWorks : ["Опалубка", "Бетон"];
  const quick = [];
  if (lastWorks.some((work) => allWorks.includes(work))) quick.push(["Как в прошлой строке: " + lastWorks.join(", "), lastWorks]);
  if (tableWorks.length && (new Set(tableWorks).size !== lastWorks.length || tableWorks.some((work) => !lastWorks.includes(work)))) {
    quick.push(["Все работы таблицы", tableWorks]);
  }
  const suggestions = rowSuggestions("who", 6);
  const chips = (items, type) => items.map((item, index) =>
    `<button type="button" data-row-${type}="${index}"${type === "work" ? ' aria-pressed="false"' : ""}>${esc(item)}</button>`).join("");
  const html = fields.map(([key, value, hint]) => inputField(columnName(key), key, value, 'placeholder="' + esc(hint) + '"')).join("") +
    `<fieldset><legend>${esc(columnName("work"))} — отметьте нужные, по строке на каждый</legend>
      <div class="row-chips row-quick">${chips(quick.map(([label]) => label), "quick")}</div>
      <div class="row-chips">${chips(allWorks, "work")}</div>
      <input name="otherWork" aria-label="другой вид работ" placeholder="другой вид работ" maxlength="200">
    </fieldset>
    <label for="add-row-date">${esc(columnName("date"))}</label>
    <div class="row-date"><span id="add-row-date-text">выбрать</span><input id="add-row-date" name="date" type="date" lang="ru"></div>
    ${inputField(columnName("who"), "who", last?.who || "", 'placeholder="подрядчик"')}
    <div class="row-chips">${chips(suggestions, "who")}</div>`;
  const selected = new Set();
  let addNext = false;
  editorForm((next && nextRowTitle(cols) || "Новая строка") + " · " + (fullTitle(table) || "таблица"), html, async (values) => {
    const continueAdding = addNext;
    addNext = false;
    const value = (name) => String(values.get(name) || "").trim();
    const u = value("uch"), z = value("zah"), c = value("con");
    const works = [...selected];
    const other = value("otherWork");
    if (other && !works.includes(other)) works.push(other);
    if (!works.length) {
      if (!u && !z && !c) throw new Error("Отметьте вид работ");
      works.push("");
    }
    const keyFor = (row) => [row.u, row.z, row.c, row.w].map(normW).join("|");
    const session = B.session;
    await pullAll(false);
    if (session !== B.session) return;
    const current = B.objs.get(table.id);
    if (current?.rev !== base.rev) throw new Error("Таблица изменилась. Откройте форму заново.");
    const currentRows = tRows(current.d);
    const seen = new Set(currentRows.map(keyFor));
    const additions = [];
    let order = currentRows.reduce((max, row) => Math.max(max, Number(row.o) || 0), 0) + 1;
    for (const work of works) {
      const data = { t: table.id, o: order, u, z, c, w: work, d: value("date"), who: value("who"), sid: "i0", ck: "k0", dwg: "d0" };
      const key = keyFor(data);
      if (seen.has(key)) continue;
      seen.add(key);
      additions.push(data);
      order++;
    }
    if (additions.length) {
      const related = additions.slice(1).map((row) => changeFor("rec", null, row));
      related.push(changeFor("table", base, fieldData(table)));
      if (!await saveObject(null, "rec", additions[0], [], related)) return;
    }
    editMessage(additions.length === works.length ? "Добавлено строк: " + additions.length :
      "Добавлено: " + additions.length + " (такие строки уже были)");
    if (continueAdding) newTableRow(B.objs.get(table.id), true);
    else closeModal();
  }, "Добавить");
  const form = $("boardEditorForm");
  form.elements.date.onchange = () => { $("add-row-date-text").textContent = form.elements.date.value.split("-").reverse().join(".") || "выбрать"; };
  const modal = $("modal");
  modal.classList.add("row-editor");
  disposeModal = () => modal.classList.remove("row-editor");
  const buttons = $("mButtons");
  const another = document.createElement("button");
  another.textContent = "Добавить и следующую";
  another.onclick = () => { addNext = true; try { form.requestSubmit(); } finally { addNext = false; } };
  buttons.prepend(another);
  const workButtons = [...form.querySelectorAll("[data-row-work]")];
  const paint = () => workButtons.forEach((button, index) => button.setAttribute("aria-pressed", String(selected.has(allWorks[index]))));
  workButtons.forEach((button, index) => {
    button.onclick = () => { if (!selected.delete(allWorks[index])) selected.add(allWorks[index]); paint(); };
  });
  form.querySelectorAll("[data-row-quick]").forEach((button, index) => {
    button.onclick = () => { selected.clear(); for (const work of quick[index][1]) if (allWorks.includes(work)) selected.add(work); paint(); };
  });
  form.querySelectorAll("[data-row-who]").forEach((button, index) => {
    button.onclick = () => { form.elements.who.value = suggestions[index]; };
  });
}

function editTableColumns(base) {
  const columns = tAllCols(base.d);
  const fields = columns.map((column, index) => inputField(colTitle(column), "n" + index, column.n || "",
    'placeholder="' + esc(colTitle(column)) + '"') +
    `<label class="check"><input type="checkbox" name="c${index}"${column.h ? "" : " checked"}> Показывать: ${esc(colTitle(column))}</label>`).join("");
  editorForm("Столбцы таблицы", fields, async (values) => {
    const cols = columns.map((column, index) => ({ ...column, n: String(values.get("n" + index)).trim(),
      h: values.has("c" + index) ? 0 : 1 }));
    if (!cols.some((column) => !column.h)) throw new Error("Оставьте хотя бы один столбец");
    if (await saveObject(base, "table", { ...fieldData(base.d), cols })) closeModal();
  });
  editorActionButtons([["Добавить столбец", () => newTableColumn(base)]]);
}

function newTableColumn(base) {
  const types = [["", "Текст"], ["num", "Число"], ["date", "Дата"], ["mark", "Отметка"], ["list", "Список"]];
  editorForm("Новый столбец", inputField("Название", "name", "", "required") +
    selectField("Тип", "type", types, "") + '<label>Варианты списка (по одному на строку)<textarea name="options" maxlength="2000"></textarea></label>',
  async (values) => {
    const name = String(values.get("name")).trim();
    const type = values.get("type");
    const options = [...new Set(values.get("options").split(/\r?\n/).map((value) => value.trim()).filter(Boolean))];
    if (!name) throw new Error("Укажите название столбца");
    const cols = tAllCols(base.d).slice();
    const standard = cols.findIndex((column) => tOrder(base.d).includes(column.k) &&
      [colTitle(column), TNAME[column.k]].some((title) => title?.toLocaleLowerCase("ru") === name.toLocaleLowerCase("ru")));
    if (standard >= 0) {
      const column = cols[standard];
      if (!column.h) { editMessage("Столбец «" + colTitle(column) + "» уже показывается."); return; }
      cols[standard] = { ...column, h: 0 };
    } else {
      if (type === "list" && !options.length) throw new Error("Добавьте варианты списка");
      const column = { k: "c" + objectId().slice(0, 12), n: name, ty: type };
      if (type === "list") column.op = options.map((value) => [value, inkColor()]);
      const work = cols.findIndex((item) => item.k === "work");
      cols.splice(work >= 0 ? work + 1 : cols.length, 0, column);
    }
    if (await saveObject(base, "table", { ...fieldData(base.d), cols })) closeModal();
  });
}

function editBoardObjectAt(x, y) {
  if (planTabAt(x, y)) { redraw(true); return; }
  const within = (box) => x >= box.l && x <= box.r && y >= box.t && y <= box.b;
  const vedom = [...B.vedoms].reverse().find((item) => within(vedomBox(item)));
  if (vedom) { statementEditor(B.objs.get(vedom.id)); return; }
  const table = [...B.tables].reverse().find((item) => within(tableBox(item)));
  if (table) {
    const base = B.objs.get(table.id);
    const zone = planZoneAt(table, x, y);
    if (zone) zoneEditor(base, curSheet(table), zone);
    else tableEditor(base);
    return;
  }
  const image = [...B.images].reverse().find((item) => within({ l: item.x, t: item.y, r: item.x + item.w, b: item.y + item.h }));
  if (image) positionEditor(B.objs.get(image.id));
}

async function moveTableBlock(base, x, y, scale) {
  const selected = base.d, placement = tablePlacement(selected);
  const root = selected._block?.root || selected;
  const members = selected._block?.cells.map(({ table }) => table) || [selected];
  if (members.some((table) => table.lk)) {
    editMessage("Открепите закреплённые таблицы блока перед перемещением или изменением размера.");
    return false;
  }
  const factor = scale / (placement.scale || 1);
  const rootX = x - (placement.x - root.x) * factor, rootY = y - (placement.y - root.y) * factor;
  const left = rootX + Math.min(...members.map((table) => tablePlacement(table).x - root.x)) * factor;
  const top = rootY + Math.min(...members.map((table) => tablePlacement(table).y - root.y)) * factor;
  const section = B.frames.filter((frame) => left >= frame.x && left < frame.x + frame.w &&
    top >= frame.y && top < frame.y + frame.h).sort((a, b) => a.w * a.h - b.w * b.h)[0];
  const dataFor = (table) => {
    // Сохраняем координаты в геометрии клиента, который расположил таблицы на доске.
    const data = { ...fieldData(table), x: rootX + (table.x - root.x) * factor,
      y: rootY + (table.y - root.y) * factor, scale };
    if (section) data.sec = section.id; else delete data.sec;
    return data;
  };
  const related = members.filter((table) => table !== selected)
    .map((table) => changeFor("table", B.objs.get(table.id), dataFor(table)));
  return saveObject(base, "table", dataFor(selected), [], related);
}

function positionEditor(base) {
  const current = base.d;
  const image = base.k === "image";
  const label = image ? "Ширина" : "Масштаб";
  const placement = base.k === "table" ? tablePlacement(current) : current;
  const ratio = image ? current.w : placement.scale || 1;
  editorForm("Положение и размер", inputField("По горизонтали", "x", placement.x, 'type="number" step="any" required') +
    inputField("По вертикали", "y", placement.y, 'type="number" step="any" required') +
    inputField(label, "size", ratio, 'type="number" step="any" min="0.0001" required'), async (values) => {
      const x = Number(values.get("x")), y = Number(values.get("y")), size = Number(values.get("size"));
      if (![x, y, size].every(Number.isFinite) || size <= 0) throw new Error("Укажите координаты и положительный размер");
      if (current.lk) throw new Error("Открепите предмет, чтобы перемещать или менять размер");
      if (base.k === "table") {
        if (await moveTableBlock(base, x, y, size)) closeModal();
        return;
      }
      const dimensions = image ? { w: size, h: current.h * size / current.w } : { scale: size };
      if (await saveObject(base, base.k, { ...fieldData(current), x, y, ...dimensions })) closeModal();
    });
  if (image || base.k === "table") editorActionButtons([[current.lk ? "Открепить" : "Закрепить", async () => {
    const data = fieldData(current);
    if (data.lk) delete data.lk; else data.lk = 1;
    if (await saveObject(base, base.k, data)) positionEditor(B.objs.get(base.id));
  }]]);
  if (image && !current.lk) editorActionButtons([["Удалить страницу", () => confirmEditorDelete("Удалить страницу с доски?", base)]]);
}

function nextStatementNumber(kind) {
  const max = B.vedoms.filter((v) => v.kind === kind).reduce((n, v) => Math.max(n, Number(String(v.num).match(/\d+\s*$/)?.[0] || 0)), 0);
  return vKind({ kind })[1] + "-" + (max + 1);
}

function statementItem(vedom, rec, order) {
  const table = B.tables.find((t) => t.id === rec.t);
  return { v: vedom.id, r: rec.id, o: order, lt: table ? fullTitle(table) : "", lu: rec.u || "",
    lz: rec.z || "", lc: rec.c || "", lw: rec.w || "", via: vedom.kind === "cust" && rec.sid === "i6" ? "an" : "" };
}

function waitingForStatement(rec, except) {
  return B.vitems.some((item) => {
    if (item.r !== rec.id || item.res || item.v === except) return false;
    const v = B.objs.get(item.v)?.d;
    return v && v.kind !== "list" && (!v.given || vAnswers(v));
  });
}

function applyIgsTransition(base, data, value, events, related) {
  const dateKey = value === "i2" ? "dcust" : value === "i3" ? "dpto" : null;
  if (dateKey) {
    const previous = recVal(base.d, dateKey);
    const today = new Date().toLocaleDateString("sv-SE");
    const leftStatus = [...B.objs.values()].some((item) => item.k === "event" && item.d.r === base.id &&
      item.d.k === "igs" && item.d.f === value && new Date(item.d.at).toLocaleDateString("sv-SE") > previous);
    if (previous !== today && (!previous || leftStatus)) {
      data[recFields.get(dateKey)] = today;
      events.push({ k: dateKey, f: previous, t: today, n: "статус в таблице" });
    }
  }
  for (const item of B.vitems) {
    if (item.r !== base.id) continue;
    const statement = B.vedoms.find((v) => v.id === item.v);
    if (!statement || statement.given || statement.kind === "list") continue;
    const viaAn = value === "i6" && statement.kind === "cust";
    if (!viaAn || item.via !== "an") {
      related.push({ base: B.objs.get(item.id), kind: "vitem", data: viaAn ? { ...fieldData(item), via: "an" } : null });
    }
  }
}

function statusChanges(rowBases, key, value) {
  return rowBases.filter((base) => recVal(base.d, key) !== value).map((base) => ({
    base, data: { ...fieldData(base.d), [recFields.get(key)]: value }
  }));
}

function bulkRowsEditor(table) {
  const records = tRows(table.d);
  if (!records.length) {
    openModal("Правка нескольких строк", "<p>В таблице пока нет строк.</p>", [["Назад", () => tableEditor(table)]]);
    return;
  }
  editorForm("Правка нескольких строк", selectField("Поле", "field", [["igs", "ИГС"], ["ck", "Чек-лист"], ["dwg", "DWG"]], "igs") +
    selectField("Новый статус", "status", [], "") +
    inputField("Найти строки", "search", "", 'type="search"') +
    '<div class="board-editor-actions"><button id="bulkSelectVisible" type="button">Отметить найденные</button> ' +
    '<button id="bulkClear" type="button">Снять отметки</button><span id="bulkCount" role="status"></span></div>' +
    records.map((record) => {
      const label = [record.u, record.z, record.c, record.w, record.ns, record.na].filter(Boolean).join(" · ") || "Строка без названия";
      return `<label class="check" data-bulk-row><input type="checkbox" name="row" value="${esc(record.id)}"> ${esc(label)}</label>`;
    }).join(""),
  async (values) => {
    const ids = values.getAll("row"), key = values.get("field"), value = values.get("status");
    if (!ids.length) throw new Error("Отметьте строки для правки");
    if (ids.length > 100) throw new Error("За один раз можно изменить до 100 строк");
    if (!value) throw new Error("Выберите новый статус");
    const changes = statusChanges(ids.map((id) => rowBases.get(id)), key, value);
    if (!changes.length) { editMessage("У отмеченных строк уже выбран этот статус"); return; }
    if (key === "igs" && value === "i9") {
      assemblyEditor(changes);
      return;
    }
    const events = changes.map(({ base }) => ({ r: base.id, k: key, f: recVal(base.d, key), t: value }));
    const related = changes.slice(1).map(({ base, data }) => changeFor("rec", base, data));
    if (key === "igs") for (const { base, data } of changes) {
      const start = events.length;
      applyIgsTransition(base, data, value, events, related);
      for (const event of events.slice(start)) event.r = base.id;
    }
    const [{ base, data }] = changes;
    if (await saveObject(base, "rec", data, events, related)) closeModal();
  });
  const form = $("boardEditorForm");
  const rowBases = new Map(records.map((record) => [record.id, B.objs.get(record.id)]));
  const rows = [...form.querySelectorAll("[data-bulk-row]")];
  const count = () => { $("bulkCount").textContent = "Отмечено: " + rows.filter((row) => row.firstElementChild.checked).length; };
  const options = () => {
    const select = form.elements.status;
    select.replaceChildren(...statuses(TGROUP[form.elements.field.value]).map((st) => new Option(st.name, st.id)));
  };
  form.elements.field.onchange = options;
  form.elements.search.oninput = () => {
    const query = form.elements.search.value.trim().toLocaleLowerCase("ru");
    for (const row of rows) row.hidden = !row.textContent.toLocaleLowerCase("ru").includes(query);
  };
  form.onchange = count;
  $("bulkSelectVisible").onclick = () => { for (const row of rows) if (!row.hidden) row.firstElementChild.checked = true; count(); };
  $("bulkClear").onclick = () => { for (const row of rows) row.firstElementChild.checked = false; count(); };
  options();
  count();
}

function assemblyEditor(changes) {
  const today = editorToday();
  const drafts = B.vedoms.filter((v) => !v.given && v.kind !== "list");
  const existing = drafts.findLast((v) => v.made === today) || [...drafts].sort((a, b) => (b.made || "").localeCompare(a.made || ""))[0];
  const eligible = changes.filter(({ data }) => !waitingForStatement(data));
  const events = changes.map(({ base }) => ({ r: base.id, k: "igs", f: recVal(base.d, "igs"), t: "i9" }));
  const run = async (create) => {
    const ids = new Set(changes.map(({ base }) => base.id));
    const currentItems = B.vitems.filter((item) => ids.has(item.r) && item.via === "an" &&
      B.vedoms.some((v) => v.id === item.v && v.kind === "cust" && !v.given));
    const related = changes.slice(1).map(({ base, data }) => changeFor("rec", base, data));
    for (const item of currentItems) related.push(changeFor("vitem", B.objs.get(item.id), { ...fieldData(item), via: "" }));
    if (eligible.length) {
      const v = existing || (create ? { id: objectId(), ...editorPlacement(), kind: "cust", num: nextStatementNumber("cust"), made: today } : null);
      if (v) {
        const rows = eligible.map(({ data }) => data);
        if (!existing) {
          related.push(changeFor("vedom", null, v));
          rows.push(...B.recs.filter((row) => !ids.has(row.id) && row.sid === "i9" && !waitingForStatement(row)));
        } else {
          related.push(changeFor("vedom", B.objs.get(v.id), fieldData(v)));
        }
        const order = Math.max(0, ...vItems(v).map((item) => Number(item.o) || 0));
        rows.forEach((row, index) => related.push(changeFor("vitem", null, statementItem(v, row, order + index + 1))));
      }
    }
    const [{ base, data }] = changes;
    if (await saveObject(base, "rec", data, events, related)) closeModal();
  };
  if (existing || !eligible.length) { run(false); return; }
  openModal("Сборка", "<p>Создать ведомость и добавить в неё схемы в «Сборке»?</p>" + editorFeedback, [
    ["Отмена", closeModal], ["Только статус", () => run(false)], ["Создать ведомость", () => run(true), true]
  ]);
}

$("statementsEditor").onclick = () => editorChoice("Ведомости", B.vedoms.map((v) => ({
  label: [v.num, vKind(v)[0], vState(v)].filter(Boolean).join(" · "), open: () => statementEditor(B.objs.get(v.id))
})), () => statementEditor(null));

function statementEditor(base) {
  const v = base?.d || { ...editorPlacement(), kind: "cust", made: editorToday() };
  const fields = (base ? "" : selectField("Вид", "kind", Object.entries(VKIND).map(([key, value]) => [key, value[0]]), v.kind)) +
    inputField("Номер", "num", v.num || "") + inputField("Кому", "to", v.to || "");
  editorForm(base ? "Ведомость " + v.num : "Новая ведомость", fields, async (value) => {
    const kind = base ? v.kind : value.get("kind");
    const data = { ...fieldData(v), id: v.id || objectId(), kind, num: String(value.get("num")).trim() || nextStatementNumber(kind),
      to: String(value.get("to")).trim() };
    if (await saveObject(base, "vedom", data)) statementEditor(B.objs.get(data.id));
  });
  if (!base) return;
  const actions = [["Схемы", () => statementRowsEditor(base)], ["Положение и размер", () => positionEditor(base)]];
  if (!v.given && v.kind !== "list") actions.push(["Передать ведомость", () => transferStatement(base)]);
  if (vAnswers(v)) actions.push(["Ответы", () => statementAnswers(base)]);
  actions.push(["Показать на доске", () => { closeModal(); const box = vedomBox(v); fitRect(box.l, box.t, box.r, box.b); }]);
  actions.push(["Удалить ведомость", () => {
    const items = vItems(v);
    const changes = items.map((i) => changeFor("vitem", B.objs.get(i.id), null));
    const events = [];
    restoreAssemblyRows(v, items, changes, events);
    confirmEditorDelete("Удалить ведомость " + v.num + "?", base, changes, events);
  }]);
  editorActionButtons(actions);
}

function statementRowsEditor(base) {
  const v = base.d;
  if (v.given && v.kind !== "list") {
    const list = vItems(v).map((item) => `<li>${esc([item.lt, item.lu, item.lz, item.lc, item.lw].filter(Boolean).join(" · "))}</li>`).join("");
    openModal("Схемы ведомости " + v.num, "<ul>" + list + "</ul>", [["Назад", () => statementEditor(base)]]);
    return;
  }
  const oldItems = new Map(vItems(v).map((item) => [item.r, item]));
  const fields = B.recs.map((rec) => {
    const t = B.objs.get(rec.t)?.d;
    const label = [t ? fullTitle(t) : "", rec.u, rec.z, rec.c, rec.w, rec.ns].filter(Boolean).join(" · ");
    return `<label class="check"><input type="checkbox" name="row" value="${esc(rec.id)}"${oldItems.has(rec.id) ? " checked" : ""}> ${esc(label || "Строка без названия")}</label>`;
  }).join("") || "<p>Добавьте строки в таблицы ИД.</p>";
  editorForm("Схемы ведомости " + v.num, fields, async (values) => {
    const selected = new Set(values.getAll("row"));
    const related = [], events = [];
    let order = Math.max(0, ...vItems(v).map((item) => Number(item.o) || 0));
    const removed = [...oldItems.values()].filter((item) => B.objs.has(item.r) && !selected.has(item.r));
    for (const item of removed) related.push(changeFor("vitem", B.objs.get(item.id), null));
    restoreAssemblyRows(v, removed, related, events);
    for (const rec of B.recs) {
      if (!selected.has(rec.id) || oldItems.has(rec.id)) continue;
      if (v.kind !== "list" && waitingForStatement(rec, v.id)) throw new Error("Одна из схем уже ожидает ответа или числится в другой ведомости");
      related.push(changeFor("vitem", null, statementItem(v, rec, ++order)));
      if (v.kind !== "list" && ["i1","i5","i7","i8"].includes(rec.sid)) {
        updateStatementRec(rec, { igs: "i9" }, v, "в сборке", related, events);
      }
    }
    if (await saveObject(base, "vedom", fieldData(v), events, related)) statementEditor(B.objs.get(v.id));
  });
}

function restoreAssemblyRows(v, items, changes, events) {
  if (v.given || v.kind === "list") return;
  for (const item of items) {
    const rec = B.objs.get(item.r)?.d;
    if (!rec || rec.sid !== "i9" || waitingForStatement(rec, v.id)) continue;
    const previous = [...B.objs.values()].filter((object) => object.k === "event" && object.d.r === rec.id &&
      object.d.k === "igs" && object.d.t === "i9").sort((a, b) => b.d.at - a.d.at)[0]?.d.f;
    updateStatementRec(rec, { igs: previous && previous !== "i9" ? previous : "i1" }, v, "убрана из сборки", changes, events);
  }
}

function updateStatementRec(rec, edits, vedom, note, changes, events) {
  const data = fieldData(rec);
  let changed = false;
  for (const [key, value] of Object.entries(edits)) {
    const old = recVal(rec, key);
    if (old === value) continue;
    data[recFields.get(key)] = value;
    events.push({ r: rec.id, k: key, f: old, t: value, vn: vedom.num, n: note });
    changed = true;
  }
  if (changed) changes.push(changeFor("rec", B.objs.get(rec.id), data));
}

function transferStatement(base) {
  const v = base.d;
  editorForm("Передать ведомость " + v.num, inputField("Дата передачи", "date", editorToday(), 'type="date" required'), async (values) => {
    const date = values.get("date"), changes = [], events = [];
    for (const item of vItems(v)) {
      const rec = B.objs.get(item.r)?.d;
      if (!rec || (v.kind === "cust" && item.via === "an")) continue;
      const edits = v.kind === "an" ? { igs: "i6" } : v.kind === "cust" ? { igs: "i2", dcust: date } : { igs: "i3", dpto: date };
      updateStatementRec(rec, edits, v, "передана ведомость", changes, events);
      if (v.kind === "pto") changes.push(changeFor("vitem", B.objs.get(item.id), { ...fieldData(item), res: "ok", rd: date }));
    }
    if (await saveObject(base, "vedom", { ...fieldData(v), given: date }, events, changes)) statementEditor(B.objs.get(v.id));
  });
}

function statementAnswers(base) {
  const v = base.d;
  const items = vItems(v);
  const html = '<div class="board-editor-list">' + items.map((item, index) =>
    `<button data-answer="${index}">${esc([item.lt, item.lz, item.lc, item.lw, resName(v, item.res || "", item)].filter(Boolean).join(" · "))}</button>`).join("") + "</div>";
  openModal("Ответы по ведомости " + v.num, html, [["Назад", () => statementEditor(base)]]);
  for (const button of $("mBody").querySelectorAll("[data-answer]")) button.onclick = () => answerEditor(base, items[Number(button.dataset.answer)]);
}

function answerEditor(statement, item) {
  const v = statement.d, base = B.objs.get(item.id);
  const an = v.kind === "an" || item.via === "an";
  const options = [["", "Ждём ответа"], ["ok", an ? "Согласовано" : "Подписано"], ["fix", "Замечания"]];
  if (an) options.push(["no", "Не согласовано"]);
  editorForm("Ответ по схеме", selectField("Ответ", "status", options, item.res || "") +
    inputField("Дата ответа", "date", item.rd || editorToday(), 'type="date" required'), async (values) => {
    const res = values.get("status"), date = values.get("date"), edits = {}, changes = [], events = [];
    const data = { ...fieldData(item), res, rd: res ? date : "" };
    const rec = B.objs.get(item.r)?.d;
    if (rec) {
      edits.igs = res === "ok" ? (an ? "i2" : "i3") : res === "fix" ? "i8" : res === "no" ? "i7" : an ? "i6" : "i2";
      const dateKey = an ? "dcust" : "dpto";
      if (res === "ok") edits[dateKey] = date;
      if (!res && item.res === "ok" && recVal(rec, dateKey) === item.rd) edits[dateKey] = "";
      updateStatementRec(rec, edits, v, resName(v, res, item), changes, events);
      if (an && v.kind === "cust" && res === "ok") Object.assign(data, { via: "", res: "", rd: "" });
    }
    changes.push(changeFor("vedom", statement, fieldData(v)));
    if (await saveObject(base, "vitem", data, events, changes)) statementAnswers(B.objs.get(v.id));
  });
}

function pdfAsset(name) { return API + "?asset=" + name; }
const PDF_CHUNK = 1024 * 1024;
const PDF_MAX_BYTES = 64 * PDF_CHUNK;

async function uploadBoardFile(file, extension, session) {
  if (!file.size || file.size > PDF_MAX_BYTES) throw new Error("Размер файла должен быть меньше 64 МБ");
  const name = "web-" + B.board + "-" + objectId() + "." + extension;
  const parts = Math.ceil(file.size / PDF_CHUNK);
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()));
  const sha = [...hash].map((value) => value.toString(16).padStart(2, "0")).join("");
  for (let part = 0; part < parts; part++) {
    const bytes = new Uint8Array(await file.slice(part * PDF_CHUNK, (part + 1) * PDF_CHUNK).arrayBuffer());
    let binary = "";
    for (let start = 0; start < bytes.length; start += 8192) binary += String.fromCharCode(...bytes.subarray(start, start + 8192));
    const result = await api("web_img_put", { board: B.board, session, file: name, parts, part,
      size: file.size, sha, data: btoa(binary) });
    if (result.exists) break;
  }
  return name;
}

async function renderPdfPage(pdf, pageNumber) {
  const page = await pdf.getPage(pageNumber);
  const natural = page.getViewport({ scale: 1 });
  const viewport = page.getViewport({ scale: 4096 / Math.max(natural.width, natural.height) });
  const canvas = document.createElement("canvas");
  canvas.width = Math.ceil(viewport.width);
  canvas.height = Math.ceil(viewport.height);
  try {
    await page.render({ canvas, viewport, background: "#fff" }).promise;
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.94));
    if (!blob) throw new Error("Не удалось подготовить страницу PDF");
    return { blob, width: canvas.width, height: canvas.height };
  } finally {
    canvas.width = canvas.height = 0;
    page.cleanup();
  }
}

function pdfPages(selection, total) {
  const result = new Set();
  for (const token of (selection || "1-" + total).split(",")) {
    const range = token.trim().match(/^(\d+)(?:\s*[-–]\s*(\d+))?$/);
    if (!range) throw new Error("Укажите страницы, например 1, 3–5");
    const first = Number(range[1]), last = Number(range[2] || range[1]);
    if (first < 1 || last < first || last > total) throw new Error("Укажите страницы от 1 до " + total);
    for (let page = first; page <= last; page++) {
      result.add(page);
      if (result.size > 30) throw new Error("За один раз можно добавить до 30 страниц. Укажите нужные страницы.");
    }
  }
  return [...result].sort((a, b) => a - b);
}

async function importPdf(file, selection, tableBase) {
  if (!file.size || file.size > PDF_MAX_BYTES) throw new Error("Выберите PDF размером до 64 МБ");
  const session = B.session;
  const pdfjs = await import(pdfAsset("pdf.min.mjs"));
  pdfjs.GlobalWorkerOptions.workerSrc = pdfAsset("pdf.worker.min.mjs");
  const load = pdfjs.getDocument({ data: await file.arrayBuffer(), cMapUrl: pdfAsset("cmaps/"), cMapPacked: true,
    standardFontDataUrl: pdfAsset("standard_fonts/"), wasmUrl: pdfAsset("wasm/"), isEvalSupported: false, enableXfa: false });
  try {
    const pdf = await load.promise;
    const pages = pdfPages(selection, pdf.numPages);
    const items = [];
    const prefix = file.name.replace(/\.pdf$/i, "").slice(0, 100);
    const origin = editorPlacement();
    let y = origin.y;
    const original = tableBase ? await uploadBoardFile(file, "pdf", session) : "";
    for (const [index, number] of pages.entries()) {
      editMessage("Загружаю страницу " + (index + 1) + " из " + pages.length + "…");
      const { blob, width, height } = await renderPdfPage(pdf, number);
      const name = await uploadBoardFile(blob, "jpg", session);
      if (tableBase) {
        items.push({ id: objectId(), f: name, pw: width, ph: height, pdf: original, pg: number - 1, n: prefix + " · " + number });
      } else {
        const w = 900 * origin.scale, h = w * height / width;
        items.push({ file: name, x: origin.x, y, w, h, pxW: width, pxH: height });
        y += h + 24 * origin.scale;
      }
    }
    if (session !== B.session) throw new Error("Войдите снова и повторите загрузку");
    return tableBase ? await saveObject(tableBase, "table",
      { ...fieldData(tableBase.d), sheets: [...sheetsOf(tableBase.d), ...items] }) :
      await saveObject(null, "image", items[0], [], items.slice(1).map((item) => changeFor("image", null, item)));
  } finally {
    await load.destroy();
  }
}

function pdfEditor(tableBase = null) {
  const description = tableBase ? "Страницы станут листами плана таблицы." : "Страницы появятся на доске по порядку.";
  editorForm("Загрузить PDF", "<p>" + description + "</p>" +
    '<label>Файл PDF<input name="file" type="file" accept="application/pdf,.pdf" required></label>' +
    inputField("Страницы", "pages", "", 'placeholder="Все страницы или, например, 1, 3–5"'),
  async (values) => {
    editMessage("Открываю PDF…");
    try {
      if (await importPdf(values.get("file"), String(values.get("pages")).trim(), tableBase)) closeModal();
    } catch (error) {
      if (error.name === "PasswordException") throw new Error("PDF защищён паролем. Выберите файл без пароля.");
      throw error;
    }
  }, "Загрузить");
}
$("boardPdf").onclick = () => pdfEditor();

function sheetEditor(base) {
  const table = base.d;
  const sheets = sheetsOf(table);
  const current = curSheet(table);
  const fields = sheets.length ? selectField("Лист", "sheet", sheets.map((sheet, index) => [sheet.id, sheetName(table, index)]), current?.id) +
    inputField("Название листа", "name", current?.n || "") : "<p>У таблицы пока нет листов плана.</p>";
  editorForm("Листы плана", fields, async (values) => {
    const id = values.get("sheet");
    if (!id) return;
    const list = sheets.map((sheet) => sheet.id === id ? { ...sheet, n: String(values.get("name")).trim() } : sheet);
    if (await saveObject(base, "table", { ...fieldData(table), sheets: list })) closeModal();
  });
  const actions = [["Добавить PDF", () => pdfEditor(base)], ["Добавить изображение", () => planImageEditor(base)]];
  if (sheets.length) {
    const selectedSheet = () => sheets.find((sheet) => sheet.id === $("boardEditorForm").elements.sheet.value);
    $("boardEditorForm").elements.sheet.onchange = () => { $("boardEditorForm").elements.name.value = selectedSheet()?.n || ""; };
    const show = () => {
      choosePlanTab(table, sheets.indexOf(selectedSheet()));
      redraw(true);
      const box = sheetBox(table);
      if (box) fitRect(box.x, box.y, box.x + box.width, box.y + box.height);
    };
    actions.push(["Элементы", () => elementsMenu(base, selectedSheet())], ["Найти элементы", () => findPlanElements(base, selectedSheet())], ["Обвести захватку", () => {
      show();
      closeModal();
      startZone(base, curSheet(table));
    }], ["Показать лист", () => { show(); closeModal(); }], ["Правка захваток", () => zoneList(base, selectedSheet())],
    ["Обрезать лист", () => cropSheetEditor(base, selectedSheet())],
    ["Удалить лист", () => {
      const sheet = selectedSheet();
      const records = B.zones.filter((zone) => zone.s === sheet.id && zone.t === table.id);
      const related = records.map((zone) => changeFor("zone", B.objs.get(zone.id), null));
      openModal("Удалить лист и его разметку?", editorFeedback, [["Отмена", closeModal], ["Удалить", async () => {
        if (await saveObject(base, "table", { ...fieldData(table), sheets: sheets.filter((item) => item.id !== sheet.id) }, [], related)) closeModal();
      }, true]]);
    }]);
  }
  editorActionButtons(actions);
}

function planImageEditor(base) {
  editorForm("Изображение для плана", '<label>Файл JPEG или PNG<input name="file" type="file" accept="image/jpeg,image/png" required></label>',
  async (values) => {
    const file = values.get("file");
    const extension = file.type === "image/png" ? "png" : file.type === "image/jpeg" ? "jpg" : "";
    if (!extension || !file.size || file.size > PDF_MAX_BYTES) throw new Error("Выберите JPEG или PNG размером до 64 МБ");
    const bitmap = await createImageBitmap(file);
    const { width, height } = bitmap;
    bitmap.close();
    const f = await uploadBoardFile(file, extension, B.session);
    const sheet = { id: objectId(), f, pw: width, ph: height, n: file.name.slice(0, 100) };
    if (await saveObject(base, "table", { ...fieldData(base.d), sheets: [...sheetsOf(base.d), sheet] })) closeModal();
  }, "Загрузить");
}

function cropSheetEditor(base, sheet) {
  const rect = sheetCrop(sheet);
  const fields = [["left", "Левый край, %"], ["top", "Верхний край, %"],
    ["right", "Правый край, %"], ["bottom", "Нижний край, %"]];
  const save = async (crop) => {
    const sheets = sheetsOf(base.d).map((item) => item.id === sheet.id ? { ...item, crop } : item);
    if (await saveObject(base, "table", { ...fieldData(base.d), sheets })) closeModal();
  };
  editorForm("Обрезать лист", fields.map(([key, label], index) =>
    inputField(label, key, +(rect[index] * 100).toFixed(3), 'type="number" min="0" max="100" step="any" required')).join(""),
  async (values) => {
    const crop = fields.map(([key]) => Number(values.get(key)) / 100);
    if (crop[2] - crop[0] < 0.001 || crop[3] - crop[1] < 0.001) throw new Error("Правая и нижняя границы должны идти после левой и верхней");
    await save(crop);
  });
  editorActionButtons([["Восстановить весь лист", () => save([0, 0, 1, 1])]]);
}

function sheetBox(table) {
  const plan = tLayout(table).plan, { x, y, scale = 1 } = tablePlacement(table);
  if (!plan) return null;
  return { x: x + PF.PAD * scale, y: y + plan.sheetTop * scale, width: plan.sheetW * scale, height: plan.sheetH * scale };
}

let zoneCapture = null;
const zoneControls = document.createElement("span");
zoneControls.className = "board-editor-actions";
zoneControls.hidden = true;
$("tools").appendChild(zoneControls);
const zoneDone = document.createElement("button");
zoneDone.type = "button";
zoneDone.onclick = finishZone;
zoneControls.appendChild(zoneDone);
for (const [label, run] of [["Отмена", cancelZone]]) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.onclick = run;
  zoneControls.appendChild(button);
}

function startZone(table, sheet, base = null, address = null) {
  zoneCapture = { table, sheet, base, address, points: [] };
  zoneDone.textContent = address ? "Готово" : "Назначить захватку";
  zoneControls.hidden = false;
  cv.classList.add("edit");
  editMessage("Отметьте на листе вершины границы, затем назначьте захватку.");
}

function startTableZone(table, row) {
  const elements = B.zones.filter((zone) => zone.t === table.id && zone.e === 1);
  const sheets = sheetsOf(table.d), current = curSheet(table.d);
  const sheet = elements.some((zone) => zone.s === current?.id) ? current :
    sheets.find((item) => elements.some((zone) => zone.s === item.id)) || current;
  if (!sheet) return;
  showPlanSheet(table.d, sheet);
  const address = { u: row.u || "", z: row.z };
  startZone(table, sheet, null, address);
  if (elements.some((zone) => zone.s === sheet.id)) {
    zoneCapture.picks = new Map();
    zoneCapture.color = assignedZoneColor(table.d, {}, address.u, address.z);
    editMessage("Захватка " + zahLabel(address.u, address.z) + " · касайтесь элементов. Повторное касание снимает отметку.");
  } else {
    editMessage("Захватка " + zahLabel(address.u, address.z) + " · отметьте вершины границы и нажмите «Готово».");
  }
}

function zoneOnScreen(zone) {
  if (zoneCapture?.elements && zoneCapture.changes.has(zone.id)) return null;
  return zoneCapture?.picks?.get(zone.id)?.data || zone;
}

function cancelZone() {
  if (!zoneCapture) return;
  zoneCapture.controller?.abort();
  zoneCapture.worker?.terminate();
  zoneCapture = null;
  elementControls.hidden = true;
  zoneControls.hidden = true;
  selectTool(editTool);
  redraw(true);
}

function addZonePoint(x, y) {
  if (!zoneCapture) return;
  const box = sheetBox(zoneCapture.table.d);
  if (!box || x < box.x || y < box.y || x > box.x + box.width || y > box.y + box.height) return;
  const [l, t, r, b] = sheetCrop(zoneCapture.sheet);
  const fx = l + (x - box.x) / box.width * (r - l), fy = t + (y - box.y) / box.height * (b - t);
  if (zoneCapture.picks) {
    const target = planZoneAt(zoneCapture.table.d, x, y);
    if (!target) { editMessage("Здесь нет элемента — коснитесь границы на листе."); return; }
    const { picks, address, color } = zoneCapture;
    if (picks.has(target.id)) picks.delete(target.id);
    else {
      const current = target.d;
      const same = zkey(current.u, current.z) === zkey(address.u, address.z);
      const assignment = same ? { u: "", z: "", color: FREE, e: 1 } : { ...address, color, e: 1 };
      picks.set(target.id, changeFor("zone", target, { ...fieldData(current), ...assignment }));
    }
    redraw(true);
    return;
  }
  const points = zoneCapture.points;
  if (points.length >= 800) return;
  if (points.length && Math.hypot(points.at(-2) - fx, points.at(-1) - fy) < 0.00001) return;
  points.push(fx, fy);
  redraw(true);
}

function drawZoneDraft(table, sheet, X, Y, zoom) {
  if (!zoneCapture || zoneCapture.table.id !== table.id || zoneCapture.sheet.id !== sheet.id) return;
  if (zoneCapture.elements) {
    ctx.fillStyle = "rgba(150,152,162,.25)";
    ctx.strokeStyle = "#087f73";
    ctx.lineWidth = 2 / zoom;
    for (const piece of zoneCapture.pieces) {
      ctx.beginPath();
      for (const ring of [piece.pts, ...(piece.h || [])]) {
        for (let i = 0; i < ring.length; i += 2) {
          if (i) ctx.lineTo(X(ring[i]), Y(ring[i + 1]));
          else ctx.moveTo(X(ring[i]), Y(ring[i + 1]));
        }
        ctx.closePath();
      }
      ctx.fill("evenodd");
      ctx.stroke();
    }
  }
  const points = zoneCapture.points;
  ctx.strokeStyle = C.accent;
  ctx.fillStyle = C.accent;
  ctx.lineWidth = 2 / zoom;
  ctx.beginPath();
  for (let i = 0; i < points.length; i += 2) {
    if (i) ctx.lineTo(X(points[i]), Y(points[i + 1]));
    else ctx.moveTo(X(points[i]), Y(points[i + 1]));
  }
  ctx.stroke();
  for (let i = 0; i < points.length; i += 2) {
    ctx.beginPath();
    ctx.arc(X(points[i]), Y(points[i + 1]), 3 / zoom, 0, Math.PI * 2);
    ctx.fill();
  }
}

async function finishZone() {
  if (!zoneCapture || savingEdit) return;
  if (zoneCapture.elements) { await finishElements(zoneCapture); return; }
  const { table, sheet, base, points, address, picks } = zoneCapture;
  if (picks) {
    if (picks.size && !await saveObject(table, "table", { ...fieldData(table.d), zc: "own" }, [], [...picks.values()])) return;
    cancelZone();
    return;
  }
  if (points.length < 6 || ringArea(points, 1) < 1e-8) { editMessage("Отметьте не менее трёх вершин с ненулевой площадью."); return; }
  zoneEditor(table, sheet, base, points.slice(), address);
}

function zoneList(table, sheet) {
  const entries = B.zones.filter((zone) => zone.t === table.id && zone.s === sheet.id).map((zone) => ({
    label: zahLabel(zone.u, zone.z) || "Без захватки", open: () => zoneEditor(table, sheet, B.objs.get(zone.id))
  }));
  if (!entries.length) { openModal("Захватки листа", "<p>Разметки пока нет.</p>", [["Назад", () => sheetEditor(table)]]); return; }
  openModal("Захватки листа", '<div class="board-editor-list">' + entries.map((entry, index) =>
    `<button data-zone="${index}">${esc(entry.label)}</button>`).join("") + "</div>", [["Назад", () => sheetEditor(table)]]);
  for (const button of $("mBody").querySelectorAll("[data-zone]")) button.onclick = entries[Number(button.dataset.zone)].open;
}

function zoneEditor(table, sheet, base, points = null, address = null) {
  const zone = base?.d || { t: table.id, s: sheet.id, pts: points, color: inkColor(), ...address };
  const rows = tRows(table.d);
  const suggestions = (field) => [...new Set(rows.map((row) => row[field]).filter(Boolean))]
    .map((value) => `<option value="${esc(value)}"></option>`).join("");
  const fields = inputField("Участок", "section", zone.u || "", 'list="zoneSections"') +
    inputField("Захватка", "sectionNumber", zone.z || "", 'list="zoneNumbers" required') +
    '<datalist id="zoneSections">' + suggestions("u") + '</datalist><datalist id="zoneNumbers">' + suggestions("z") + '</datalist>';
  editorForm("Захватка на плане", fields, async (values) => {
    const z = String(values.get("sectionNumber")).trim();
    if (!z) throw new Error("Укажите номер или название захватки");
    const u = String(values.get("section")).trim();
    const data = { ...fieldData(zone), u, z };
    if (table.d.zc === "own") data.color = assignedZoneColor(table.d, zone, u, z);
    if (points) { data.pts = points; delete data.h; }
    if (await saveObject(base, "zone", data, [], [changeFor("table", table, fieldData(table.d))])) {
      cancelZone();
      closeModal();
    }
  });
  if (base && !points) editorActionButtons([["Перерисовать границу", () => {
    choosePlanTab(table.d, sheetsOf(table.d).indexOf(sheet));
    const box = sheetBox(table.d);
    fitRect(box.x, box.y, box.x + box.width, box.y + box.height);
    closeModal();
    startZone(table, sheet, base);
  }], ["Удалить захватку", () => confirmEditorDelete("Удалить границу захватки?", base)]]);
}

const planModes = [
  ["0", "Несущие стены и пилоны"],
  ["1", "Ненесущие стены"],
  ["2", "Плита перекрытия"]
];
const layerRoles = { CUT: "контуры", HATCH: "штриховка", SLAB: "плита", ANNOT: "размеры, текст, оси",
  HIDDEN: "невидимые линии", OPENING: "проёмы", OTHER: "прочее" };

function planWorkerRequest(worker, payload, transfers = [], signal) {
  return new Promise((resolve, reject) => {
    let timeout;
    const cleanup = () => {
      clearTimeout(timeout);
      worker.removeEventListener("message", message);
      worker.removeEventListener("error", failed);
      signal?.removeEventListener("abort", aborted);
    };
    const message = (event) => {
      cleanup();
      if (event.data.error) reject(new Error(event.data.error));
      else resolve(event.data);
    };
    const failed = () => {
      cleanup();
      reject(new Error("Не удалось запустить распознавание линий PDF"));
    };
    const aborted = () => { cleanup(); reject(new Error("Поиск отменён")); };
    if (signal?.aborted) { aborted(); return; }
    signal?.addEventListener("abort", aborted, { once: true });
    worker.addEventListener("message", message);
    worker.addEventListener("error", failed);
    timeout = setTimeout(() => {
      cleanup();
      worker.terminate();
      reject(new Error("Поиск занял слишком много времени. Попробуйте обрезать лист до участка работ."));
    }, 120000);
    worker.postMessage(payload, transfers);
  });
}

async function readPlanPdf(name, signal) {
  const params = { board: B.board, key: B.key, file: name };
  const first = await api("img_get", { ...params, part: 0 });
  if (!Number.isInteger(first.size) || first.size < 1 || first.size > PDF_MAX_BYTES) throw new Error("Размер исходного PDF выходит за пределы 64 МБ");
  const bytes = new Uint8Array(first.size);
  let offset = 0;
  for (let part = 0; part < first.parts; part++) {
    if (signal?.aborted) throw new Error("Поиск отменён");
    const chunk = b64(part === 0 ? first.data : (await api("img_get", { ...params, part })).data);
    if (offset + chunk.length > bytes.length) throw new Error("PDF загрузился не полностью");
    bytes.set(chunk, offset);
    offset += chunk.length;
  }
  if (offset !== bytes.length) throw new Error("PDF загрузился не полностью");
  return bytes.buffer;
}

function pickPlanSource(table, sheet) {
  editorForm("Исходный PDF для поиска границ",
    "<p>Выберите PDF и страницу того же чертежа. Изображение листа и его разметка сохранятся.</p>" +
    '<label>Файл PDF<input type="file" name="pdf" accept="application/pdf,.pdf" required></label>' +
    inputField("Номер страницы", "page", 1, 'type="number" min="1" step="1" required'),
  async (values) => {
    const file = values.get("pdf"), page = Number(values.get("page")) - 1;
    if (!file.size || file.size > PDF_MAX_BYTES) throw new Error("Выберите PDF размером до 64 МБ");
    const worker = new Worker(pdfAsset("plan-worker-bootstrap.js"));
    try {
      const bytes = await file.arrayBuffer();
      const result = await planWorkerRequest(worker, { op: "load", bytes, page }, [bytes]);
      if (!result.pathCount) throw new Error("На этой странице PDF нет векторных линий. Выберите исходный чертёж.");
    } finally {
      worker.terminate();
    }
    const pdf = await uploadBoardFile(file, "pdf", B.session);
    const data = { ...fieldData(table.d), sheets: sheetsOf(table.d).map((item) =>
      item.id === sheet.id ? { ...item, pdf, pg: page } : item) };
    if (await saveObject(table, "table", data)) {
      const current = B.objs.get(table.id);
      findPlanElements(current, sheetsOf(current.d).find((item) => item.id === sheet.id));
    }
  });
}

async function findPlanElements(table, sheet) {
  if (!sheet.pdf) { pickPlanSource(table, sheet); return; }
  const controller = new AbortController();
  openModal("Найти элементы", '<p id="planLoading">Читаю линии из исходного PDF…</p>', [["Отмена", () => {
    controller.abort();
    closeModal();
  }]]);
  const loading = $("planLoading");
  let worker;
  let keepWorker = false;
  disposeModal = () => { controller.abort(); worker?.terminate(); };
  const isCurrent = () => loading.isConnected && !$("modal").hidden && !controller.signal.aborted;
  try {
    const bytes = await readPlanPdf(sheet.pdf, controller.signal);
    if (!isCurrent()) return;
    worker = new Worker(pdfAsset("plan-worker-bootstrap.js"));
    const loaded = await planWorkerRequest(worker, { op: "load", bytes, page: sheet.pg || 0 }, [bytes], controller.signal);
    if (!isCurrent()) return;
    if (!loaded.pathCount) {
      openModal("В PDF нет векторных линий", "<p>Для поиска нужен исходный чертёж. На отсканированном листе можно обвести границы вручную.</p>",
        [["Закрыть", closeModal], ["Выбрать PDF", () => pickPlanSource(table, sheet)]]);
      return;
    }
    const preference = "viadesk-plan-layers-" + B.board;
    const saved = JSON.parse(lsGet(preference) || "{}") || {};
    const suggested = table.d.kind === "kj_slab" ? "2" : /ненесущ/i.test(table.d.title) ? "1" : "0";
    const fields = selectField("Что искать", "mode", planModes, suggested) +
      "<details><summary>Слои чертежа</summary>" + loaded.layers.map((layer, index) => {
        const checked = Object.hasOwn(saved, layer.name) ? saved[layer.name] : layer.auto;
        return `<label class="check"><input type="checkbox" name="layer" value="${index}"${checked ? " checked" : ""}> ${esc(layer.name || "Без слоя")} · ${esc(layerRoles[layer.role])}, ${layer.count}</label>`;
      }).join("") + "</details>";
    disposeModal = null;
    editorForm("Найти элементы", fields, async (values) => {
      const selected = new Set(values.getAll("layer").map(Number));
      if (!selected.size) throw new Error("Выберите хотя бы один слой");
      const layers = loaded.layers.filter((_, index) => selected.has(index)).map((layer) => layer.name);
      lsSet(preference, JSON.stringify(Object.fromEntries(loaded.layers.map((layer, index) => [layer.name, selected.has(index)]))));
      editMessage("Ищу контуры по линиям чертежа…");
      const found = await planWorkerRequest(worker, { op: "find", mode: Number(values.get("mode")), crop: sheetCrop(sheet), layers }, [], controller.signal);
      if (controller.signal.aborted) return;
      if (!found.elements.length) { editMessage(found.message); return; }
      confirmPlanElements(table, sheet, found);
    }, "Найти");
    keepWorker = true;
    disposeModal = () => { controller.abort(); worker.terminate(); };
  } catch (error) {
    if (isCurrent()) loading.textContent = error.message;
  } finally {
    if (!keepWorker) worker?.terminate();
  }
}

function insidePlanRing(points, x, y) {
  let inside = false;
  for (let i = 0, j = points.length - 2; i < points.length; j = i, i += 2) {
    const ax = points[i], ay = points[i + 1], bx = points[j], by = points[j + 1];
    if ((ay > y) !== (by > y) && x < ax + (bx - ax) * (y - ay) / (by - ay)) inside = !inside;
  }
  return inside;
}

function insidePlanZone(zone, x, y) {
  return insidePlanRing(zone.pts, x, y) && !(zone.h || []).some((hole) => insidePlanRing(hole, x, y));
}

function confirmPlanElements(table, sheet, found) {
  const existing = B.zones.filter((zone) => zone.t === table.id && zone.s === sheet.id);
  const assigned = existing.filter((zone) => !isFree(zone));
  const elements = found.elements.filter(({ outer }) => {
    let x = 0, y = 0;
    for (let i = 0; i < outer.length; i += 2) { x += outer[i]; y += outer[i + 1]; }
    return !assigned.some((zone) => insidePlanZone(zone, x * 2 / outer.length, y * 2 / outer.length));
  });
  const replace = existing.filter(isFree);
  if (!elements.length) { openModal("Разметка листа", "<p>Новых элементов нет. Найденные контуры уже размечены.</p>", [["Закрыть", closeModal]]); return; }
  if (elements.length + replace.length >= 1000) {
    editMessage("Слишком много контуров для одной правки. Обрежьте лист до участка работ.");
    return;
  }
  const seams = [...(sheet.seams || [])];
  for (const seam of found.seams) if (!seams.some((saved) => saved.every((x, index) => Math.abs(x - seam[index]) < 0.002))) seams.push(seam);
  const sheets = sheetsOf(table.d).map((item) => item.id === sheet.id ? { ...item, seams } : item);
  const related = replace.map((zone) => changeFor("zone", B.objs.get(zone.id), null));
  for (const { outer, holes } of elements) related.push(changeFor("zone", null, {
    t: table.id, s: sheet.id, u: "", z: "", color: FREE, e: 1, pts: outer, ...(holes.length ? { h: holes } : {})
  }));
  openModal("Применить разметку?", `<p>${esc(found.message)}. Добавится контуров: ${elements.length}.</p>
    <p>Заменится неразмеченных элементов: ${replace.length}. Назначенные захватки сохранятся.</p>` + editorFeedback,
  [["Отмена", closeModal], ["Применить", async () => {
    if (!await saveObject(table, "table", { ...fieldData(table.d), sheets, zc: "own" }, [], related)) return;
    const current = B.objs.get(table.id)?.d;
    if (current) showPlanSheet(current, sheet);
    closeModal();
  }, true]]);
}

function showPlanSheet(table, sheet) {
  const index = sheetsOf(table).findIndex((item) => item.id === sheet.id);
  choosePlanTab(table, index);
  const box = sheetBox(table);
  if (box) fitRect(box.x, box.y, box.x + box.width, box.y + box.height);
}

function planZoneAt(table, x, y) {
  const sheet = curSheet(table), box = sheetBox(table);
  if (!sheet || !box || x < box.x || y < box.y || x > box.x + box.width || y > box.y + box.height) return null;
  const [l, t, r, b] = sheetCrop(sheet);
  const fx = l + (x - box.x) / box.width * (r - l), fy = t + (y - box.y) / box.height * (b - t);
  const zone = B.zones.findLast((item) => item.t === table.id && item.s === sheet.id && insidePlanZone(item, fx, fy));
  return zone && B.objs.get(zone.id);
}

const planColors = [0xff2979ff, 0xff2ea043, 0xffff9800, 0xff9c27b0, 0xff00acc1, 0xffe53935,
  0xff7cb342, 0xff795548, 0xffe91e63, 0xff3f51b5, 0xffffc107, 0xff009688].map((color) => color | 0);

function assignedZoneColor(table, zone, u, z) {
  const key = zkey(u, z);
  if (zone.z && zkey(zone.u, zone.z) === key && zone.color !== FREE) return zone.color;
  const siblings = B.zones.filter((other) => other.id !== zone.id && other.t === table.id && !isFree(other));
  const sibling = siblings.find((other) => zkey(other.u, other.z) === key);
  if (sibling) return sibling.color;
  const used = new Set(siblings.map((other) => other.color));
  for (const color of planColors) if (!used.has(color)) return color;
  for (let i = 0; i < 400; i++) {
    // Разнести близкие по номеру захватки по разным секторам оттенков.
    const hue = ((i * 137.508 + 17) % 360) / 60;
    const value = i % 2 ? 0.62 : 0.88;
    const chroma = value * (i % 3 === 2 ? 0.5 : 0.72);
    const mid = chroma * (1 - Math.abs(hue % 2 - 1));
    const rgb = [[chroma, mid, 0], [mid, chroma, 0], [0, chroma, mid], [0, mid, chroma], [mid, 0, chroma], [chroma, 0, mid]][Math.floor(hue)];
    const color = rgb.reduce((argb, component) => (argb << 8) | Math.round((value - chroma + component) * 255), 255);
    if (!used.has(color)) return color;
  }
  return inkColor();
}

function editorList(title, options, choose) {
  const html = '<div class="board-editor-list">' + options.map((label, i) =>
    `<button type="button" data-editor-choice="${i}">${esc(label)}</button>`).join("") + "</div>";
  openModal(title, html, [["Отмена", closeModal]]);
  for (const button of $("mBody").querySelectorAll("[data-editor-choice]")) {
    button.onclick = () => choose(Number(button.dataset.editorChoice));
  }
}

function openProjectAt(base, layout, x, y) {
  if (layout.vparts.length && y >= 60) {
    const works = [...new Map(layout.vol.map((value) => [normW(value.work), value.work])).values()];
    const partWidth = (layout.w - 150 - 210) / layout.vparts.length;
    const part = x >= 150 ? layout.vparts[Math.floor((x - 150) / partWidth)]?.[0] : undefined;
    projectVolumeEditor(base, works[Math.floor((y - 60) / 80)], part);
  } else {
    projectVolumeEditor(base, !layout.vparts.length && y >= 34 ? layout.vol[Math.floor((y - 34) / 48)]?.work : undefined);
  }
}

function parseVolume(value) {
  const match = String(value).trim().replace(/(?<=\d)[\s\u00a0\u202f](?=\d{3}(\D|$))/g, "").match(/\d+(?:[.,]\d+)?/);
  if (!match) return "";
  const number = Number(match[0].replace(",", "."));
  return Number.isFinite(number) ? number.toFixed(3).replace(/\.?0+$/, "") || "0" : "";
}

function volumeInput(value) {
  return `<input name="volume" aria-label="Объём" inputmode="decimal" placeholder="0,000" maxlength="40" value="${esc(String(value || "").replace(".", ","))}">`;
}

function volumeDialogStyle() {
  $("modal").classList.add("row-editor");
  disposeModal = () => $("modal").classList.remove("row-editor");
  $("boardEditorForm").elements.volume.focus();
}

function projectVolumeEditor(base, work, part) {
  const table = base.d, rows = tRows(table);
  if (work === undefined) {
    const suggestions = [...new Map([
      ...volumes(table, rows).map((value) => value.work), ...rows.map((row) => row.w).filter(Boolean),
      ...(tKind(table)?.works || []), ...standardTableWorks
    ].map((value) => [normW(value), value])).values()];
    editorList("Проект — какой вид работ? · " + fullTitle(table), suggestions,
      (index) => projectVolumeEditor(base, suggestions[index]));
    return;
  }
  const parts = tParts(table);
  if (parts.length && !parts.some(([key]) => key === part)) {
    editorList("Проект · " + work + " — какая часть?", parts.map(([, name]) => name),
      (index) => projectVolumeEditor(base, work, parts[index][0]));
    return;
  }
  const key = part || "";
  const workKey = normW(work === "Без вида работ" ? "" : work);
  const old = planOf(table, workKey, key);
  let unit = old?.u || unitFor(table, workKey);
  const units = ["м³", "м²", "т", "шт", "м", "п.м."];
  const partName = parts.find(([id]) => id === key)?.[1];
  const label = partName ? work + " · " + partName : work;
  const update = async (given) => {
    const plan = (table.plan || []).filter((entry) => normW(entry.w) !== workKey || (entry.p || "") !== key);
    if (given !== null) plan.push({ w: old?.w ?? (workKey ? work : ""), v: given, u: unit, ...(key ? { p: key } : {}) });
    if (await saveObject(base, "table", { ...fieldData(table), plan })) closeModal();
  };
  editorForm("Объём по проекту · " + label + " · " + fullTitle(table),
    volumeInput(old?.v) + '<fieldset><legend>Единица</legend><div class="row-chips">' + units.map((item, index) =>
      `<button type="button" data-unit="${index}" aria-pressed="${item === unit}">${item}</button>`).join("") + "</div></fieldset>" +
    '<p class="small">Факт — сумма столбца «' + esc(partName ? "Объём · " + partName : "Объём по схеме") +
    "» строк «" + esc(work) + "». Разница и процент — внизу таблицы.</p>",
  async (values) => {
    const amount = parseVolume(values.get("volume"));
    if (!amount) throw new Error("Проект — числом, например 310");
    await update(amount);
  }, "Готово");
  volumeDialogStyle();
  const buttons = [...$("boardEditorForm").querySelectorAll("[data-unit]")];
  for (const [index, button] of buttons.entries()) button.onclick = () => {
    unit = units[index];
    for (const [i, other] of buttons.entries()) other.setAttribute("aria-pressed", String(i === index));
  };
  if (old) editorActionButtons([["Убрать проект", () => update(null)]]);
}

function factVolumeEditor(base, column) {
  const record = base.d, table = B.objs.get(record.t)?.d;
  const part = partOf(column.k);
  const old = recVal(record, column.k);
  const unit = table ? unitFor(table, record.w || "") : "";
  const save = async (amount) => {
    if (amount === old) { closeModal(); return; }
    const data = fieldData(record);
    if (part) {
      data.vp = { ...data.vp };
      if (amount) data.vp[part] = amount;
      else delete data.vp[part];
    } else data.v = amount;
    if (await saveObject(base, "rec", data, [{ k: column.k, f: old, t: amount }])) closeModal();
  };
  const address = [record.u, record.z, record.c, record.w].filter(Boolean).join(" · ");
  editorForm((part ? "Объём · " : "") + colTitle(column) + (address ? " · " + address : ""),
    '<div class="row">' + volumeInput(old) + "<span>" + esc(unit) + '</span></div><p class="small">Объём из исполнительной схемы. Итог и разница с проектом — внизу таблицы.</p>',
  async (values) => {
    const raw = String(values.get("volume") || "").trim(), amount = parseVolume(raw);
    if (raw && !amount) throw new Error("Объём — числом, например 42,3");
    await save(amount);
  }, "Готово");
  volumeDialogStyle();
  editorActionButtons([["Без объёма", () => save("")]]);
}

const elementGaps = [0, 3, 6, 10, 15, 22];

function planColorMenu(table) {
  editorList("Цвет захваток на плане", ["По ИГС — видно, что сдано, что висит", "Свой цвет у каждой захватки"], async (index) => {
    if (await saveObject(table, "table", { ...fieldData(table.d), zc: index === 1 ? "own" : "" })) closeModal();
  });
}

function planAddSheet(table) {
  editorList("План под таблицей", ["Изображение", "PDF"], (index) => index === 0 ? planImageEditor(table) : pdfEditor(table));
}

function outlineZoneMenu(table, sheet) {
  const rows = [...new Map(tRows(table.d).filter((row) => row.u || row.z).map((row) => [
    zkey(row.u, row.z), { u: row.u || "", z: row.z || "" }
  ])).values()];
  if (!rows.length) { editMessage("В таблице пока нет захваток — сначала «+ строка»."); return; }
  const labels = rows.map((row) => zahLabel(row.u, row.z) + (B.zones.some((zone) => zone.t === table.id &&
    zkey(zone.u, zone.z) === zkey(row.u, row.z)) ? " ✓" : ""));
  editorList("Обвести захватку · " + fullTitle(table.d), labels, (index) => startElements(table, sheet, "magic", rows[index]));
}

function elementsMenu(table, sheet) {
  if (!sheet) { sheetEditor(table); return; }
  const existing = B.zones.filter((zone) => zone.e === 1 && zone.t === table.id && zone.s === sheet.id);
  const actions = [
    ["Найти элементы на листе…", () => findPlanElements(table, sheet)],
    ["Ножницы / шов — разрезать элемент", () => startElements(table, sheet, "split")],
    ["Добавить элемент вручную", () => startElements(table, sheet, "magic")],
    ["Убрать элементы касанием", () => startElements(table, sheet, "erase")]
  ];
  if (existing.length) actions.push(["Убрать всю разметку листа (" + existing.length + ")", () => {
    const data = { ...fieldData(table.d), sheets: sheetsOf(table.d).map((entry) =>
      entry.id === sheet.id ? { ...entry, seams: [] } : entry) };
    confirmPlanRemoval("Убрать всю разметку листа и швы?", table, data, existing);
  }]);
  actions.push(["Убрать этот лист из таблицы…", () => {
    const data = { ...fieldData(table.d), sheets: sheetsOf(table.d).filter((entry) => entry.id !== sheet.id) };
    const zones = B.zones.filter((zone) => zone.t === table.id && zone.s === sheet.id);
    confirmPlanRemoval("Убрать лист из таблицы?", table, data, zones);
  }]);
  editorList("Элементы · " + sheetName(table.d, sheetsOf(table.d).indexOf(sheet)),
    actions.map(([label]) => label), (index) => actions[index][1]());
}

function confirmPlanRemoval(title, table, data, zones) {
  openModal(title, editorFeedback, [["Отмена", closeModal], ["Убрать", async () => {
    if (await saveObject(table, "table", data, [], zones.map((zone) => changeFor("zone", B.objs.get(zone.id), null)))) closeModal();
  }, true]]);
}

const elementControls = document.createElement("span");
elementControls.className = "board-editor-actions";
elementControls.hidden = true;
$("tools").insertBefore(elementControls, zoneControls);

function startElements(table, sheet, tool, address = null) {
  cancelZone();
  closeModal();
  showPlanSheet(table.d, sheet);
  startZone(table, sheet);
  const color = address ? assignedZoneColor(table.d, {}, address.u, address.z) : FREE;
  Object.assign(zoneCapture, { elements: true, tool, address, color, gap: 3, pieces: [], changes: new Map(), seams: [],
    undo: [], trail: [], controller: new AbortController(), worker: null, busy: false });
  zoneDone.textContent = "Готово";
  showElementTools();
  hintElementTool(tool);
}

function hintElementTool(tool) {
  const hints = { magic: "Коснитесь внутри элемента; при разрыве увеличьте зазор.",
    rect: "Протяните от угла до угла.", circle: "Протяните по диагонали области.",
    points: "Отметьте вершины, затем нажмите «Замкнуть» или коснитесь первой точки. «Готово» сохраняет разметку.",
    erase: "Касайтесь элементов, которые нужно убрать.", split: "Проведите линию поперёк элемента по месту шва.",
    brush: "Проведите кистью по стенам.", cut: "Проведите по части контура, которую нужно убрать." };
  const address = zoneCapture?.address;
  editMessage((address ? "Захватка " + zahLabel(address.u, address.z) + " · " : "") + hints[tool]);
}

function showElementTools() {
  const state = zoneCapture;
  elementControls.hidden = !state?.elements;
  if (!state?.elements) return;
  const tools = [["split", "Ножницы / шов"], ["erase", "Убрать"], ["magic", "Волшебная"], ["rect", "▭"],
    ["circle", "◯"], ["points", "По точкам"], ["brush", "Кисть по стенам"], ["cut", "Стереть лишнее"]];
  elementControls.replaceChildren();
  for (const [id, label] of tools) {
    if (state.address && (id === "split" || id === "erase")) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.setAttribute("aria-pressed", String(state.tool === id));
    button.onclick = () => {
      if (state.busy) return;
      if (state.tool === "points") closeElementPoints(state);
      state.tool = id;
      showElementTools();
      hintElementTool(id);
      redraw(true);
    };
    elementControls.appendChild(button);
  }
  const action = (label, run) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.onclick = () => { if (!state.busy) run(); };
    elementControls.appendChild(button);
  };
  if (state.tool === "magic") {
    action("Зазор −", () => { state.gap = Math.max(0, state.gap - 1); showElementTools(); });
    action("+ (" + state.gap + ")", () => { state.gap = Math.min(elementGaps.length - 1, state.gap + 1); showElementTools(); });
  }
  if (state.tool === "points") action("Замкнуть", () => {
    if (!validElementPoints(state.points)) { editMessage("Отметьте минимум три вершины, образующие контур."); return; }
    closeElementPoints(state);
    hintElementTool(state.tool);
    redraw(true);
  });
  if (!state.address) action("Найти…", () => {
    if (state.points.length || state.pieces.length || state.changes.size) { editMessage("Сначала нажмите «Готово» или «Отмена» для текущей разметки."); return; }
    cancelZone();
    findPlanElements(state.table, state.sheet);
  });
  action("Отменить", () => {
    if (state.points.length) state.points = state.points.slice(0, -2);
    else {
      const previous = state.undo.pop();
      if (!previous) return;
      Object.assign(state, previous);
    }
    redraw(true);
  });
}

function keepElementUndo(state) {
  state.undo.push({ pieces: state.pieces.slice(), changes: new Map(state.changes), seams: state.seams.slice() });
}

function elementPiece(state, pts, source = null, holes = []) {
  const address = state.address || { u: "", z: "" };
  const e = !state.address || B.zones.some((zone) => zone.t === state.table.id && zone.e === 1) ? 1 : 0;
  const zone = { t: state.table.id, s: state.sheet.id, ...address, color: state.color,
    ...(source ? fieldData(source) : {}), e, pts, h: holes };
  delete zone.id;
  return zone;
}

function validElementPoints(points) {
  return points.length >= 6 && ringArea(points, 1) > 1e-8;
}

function closeElementPoints(state) {
  if (validElementPoints(state.points)) {
    keepElementUndo(state);
    state.pieces.push(elementPiece(state, state.points.slice()));
  }
  state.points = [];
}

function elementCoordinates(state, x, y, clamp = false) {
  const box = sheetBox(state.table.d);
  if (!box) return null;
  const u = (x - box.x) / box.width, v = (y - box.y) / box.height;
  if (!clamp && (u < 0 || u > 1 || v < 0 || v > 1)) return null;
  const [l, t, r, b] = sheetCrop(state.sheet);
  return [l + Math.max(0, Math.min(1, u)) * (r - l), t + Math.max(0, Math.min(1, v)) * (b - t)];
}

function trackElementPoint(x, y) {
  const state = zoneCapture;
  if (!state?.elements || !["brush", "cut"].includes(state.tool)) return;
  const last = state.trail.at(-1);
  if (state.trail.length < 600 && (!last || Math.hypot(x - last[0], y - last[1]) * cam.z >= 3)) state.trail.push([x, y]);
}

function currentElements(state) {
  const originals = B.zones.filter((zone) => zone.t === state.table.id && zone.s === state.sheet.id &&
    !state.changes.has(zone.id));
  return [...originals, ...state.pieces].filter((zone) => !state.address ||
    zkey(zone.u, zone.z) === zkey(state.address.u, state.address.z));
}

async function elementRaster(state) {
  if (state.raster) return state.raster;
  const saved = IMG.get(state.sheet.f)?.blob || await DB.get("images", state.sheet.f);
  const data = saved || new Blob([await readPlanPdf(state.sheet.f, state.controller.signal)]);
  if (state.controller.signal.aborted) throw new Error("Разметка отменена");
  const bitmap = await createImageBitmap(data);
  const [l, t, r, b] = sheetCrop(state.sheet);
  const sw = bitmap.width * (r - l), sh = bitmap.height * (b - t), scale = Math.min(1, 2048 / Math.max(sw, sh));
  const canvas = document.createElement("canvas");
  const w = canvas.width = Math.max(1, Math.round(sw * scale)), h = canvas.height = Math.max(1, Math.round(sh * scale));
  const ctx2 = canvas.getContext("2d", { willReadFrequently: true });
  try {
    ctx2.fillStyle = "white";
    ctx2.fillRect(0, 0, w, h);
    ctx2.drawImage(bitmap, l * bitmap.width, t * bitmap.height, sw, sh, 0, 0, w, h);
    const pixels = ctx2.getImageData(0, 0, w, h).data;
    const gray = new Uint8Array(w * h);
    for (let i = 0; i < gray.length; i++) gray[i] = (pixels[4 * i] * 299 + pixels[4 * i + 1] * 587 + pixels[4 * i + 2] * 114) / 1000;
    const bytes = gray.buffer;
    await planWorkerRequest(state.worker, { op: "raster", width: w, height: h, bytes }, [bytes], state.controller.signal);
    const toRaster = ([x, y]) => [(x - l) * w / (r - l), (y - t) * h / (b - t)];
    const fromRaster = (coords) => coords.map((pixel, index) => index % 2 ? t + pixel * (b - t) / h : l + pixel * (r - l) / w);
    return state.raster = { w, h, toRaster, fromRaster };
  } finally {
    bitmap.close();
    canvas.width = canvas.height = 0;
  }
}

async function finishElementGesture(x0, y0, x1, y1) {
  const state = zoneCapture;
  if (!state?.elements || state.busy || savingEdit) return;
  const start = elementCoordinates(state, x0, y0), end = elementCoordinates(state, x1, y1, true);
  if (!start || !end) return;
  const size = Math.hypot(x1 - x0, y1 - y0) * cam.z;
  const tool = state.tool;
  if (tool === "points") {
    const box = sheetBox(state.table.d), [l, t, r, b] = sheetCrop(state.sheet);
    const distance = Math.hypot((end[0] - state.points[0]) * box.width / (r - l), (end[1] - state.points[1]) * box.height / (b - t)) * cam.z;
    if (state.points.length >= 6 && distance < 24) closeElementPoints(state);
    else if (state.points.length < 800) state.points.push(...end);
  } else if (tool === "rect" || tool === "circle") {
    if (Math.abs(x1 - x0) * cam.z < 12 || Math.abs(y1 - y0) * cam.z < 12) { hintElementTool(tool); return; }
    const [ax, ay] = start, [bx, by] = end;
    const points = tool === "rect" ? [ax, ay, bx, ay, bx, by, ax, by] :
      Array.from({ length: 48 }, (_, i) => {
        const angle = i * Math.PI / 24;
        return [(ax + bx + (bx - ax) * Math.cos(angle)) / 2, (ay + by + (by - ay) * Math.sin(angle)) / 2];
      }).flat();
    keepElementUndo(state);
    state.pieces.push(elementPiece(state, points));
  } else if (tool === "erase") {
    const hit = currentElements(state).findLast((zone) => zone.e === 1 && insidePlanZone(zone, ...end));
    if (!hit) { editMessage("Здесь нет элемента."); return; }
    keepElementUndo(state);
    if (hit.id) state.changes.set(hit.id, changeFor("zone", B.objs.get(hit.id), null));
    else state.pieces = state.pieces.filter((piece) => piece !== hit);
  } else {
    if ((tool === "split" && size < 4) || (tool === "magic" && size > 5)) { hintElementTool(tool); return; }
    state.busy = true;
    try {
      state.worker ||= new Worker(pdfAsset("plan-worker-bootstrap.js"));
      if (tool === "magic" || tool === "brush") {
        editMessage("Ищу контур…");
        const raster = await elementRaster(state);
        const result = tool === "magic" ?
          await planWorkerRequest(state.worker, { op: "magic", x: Math.floor(raster.toRaster(start)[0]),
            y: Math.floor(raster.toRaster(start)[1]), gap: elementGaps[state.gap] }, [], state.controller.signal) :
          await planWorkerRequest(state.worker, { op: "brush", path: [...state.trail, [x1, y1]]
            .flatMap(([x, y]) => raster.toRaster(elementCoordinates(state, x, y, true))),
            radius: 14 / cam.z / sheetBox(state.table.d).width * raster.w }, [], state.controller.signal);
        const contours = tool === "magic" ? (result.points.length >= 6 ? [result.points] : []) : result.pieces;
        if (!contours.length || result.leaked) {
          editMessage(result.leaked ? "Заливка дошла до края плана. Увеличьте зазор или обведите границу." :
            "Контур не найден. Коснитесь ближе к середине или обведите вручную.");
          return;
        }
        keepElementUndo(state);
        for (const contour of contours) state.pieces.push(elementPiece(state, raster.fromRaster(contour)));
      } else {
        await cutPlanElements(state, start, end, x1, y1);
      }
    } catch (error) {
      if (!state.controller.signal.aborted) editMessage(error.message);
    } finally {
      state.busy = false;
    }
  }
  redraw(true);
}

async function cutPlanElements(state, start, end, x, y) {
  const aspect = state.sheet.ph / state.sheet.pw || 0.7;
  const scissors = state.tool === "split";
  const line = [...start, ...end];
  if (scissors) {
    const angle = Math.atan2(Math.abs(line[3] - line[1]) * aspect, Math.abs(line[2] - line[0]));
    if (angle < 7 * Math.PI / 180) line[1] = line[3] = (line[1] + line[3]) / 2;
    if (angle > 83 * Math.PI / 180) line[0] = line[2] = (line[0] + line[2]) / 2;
  }
  const path = scissors ? line : [...state.trail, [x, y]].flatMap(([px, py]) => elementCoordinates(state, px, py, true));
  const elements = currentElements(state);
  const radius = 14 / cam.z / sheetBox(state.table.d).width * (sheetCrop(state.sheet)[2] - sheetCrop(state.sheet)[0]);
  const pad = scissors ? 0 : radius / Math.min(1, aspect);
  let l = Infinity, t = Infinity, r = -Infinity, b = -Infinity;
  for (let i = 0; i < path.length; i += 2) {
    l = Math.min(l, path[i]); r = Math.max(r, path[i]); t = Math.min(t, path[i + 1]); b = Math.max(b, path[i + 1]);
  }
  const candidates = elements.map((element, id) => {
    let el = Infinity, et = Infinity, er = -Infinity, eb = -Infinity;
    for (let i = 0; i < element.pts.length; i += 2) {
      el = Math.min(el, element.pts[i]); er = Math.max(er, element.pts[i]);
      et = Math.min(et, element.pts[i + 1]); eb = Math.max(eb, element.pts[i + 1]);
    }
    return el <= r + pad && er >= l - pad && et <= b + pad && eb >= t - pad ?
      { id, outer: element.pts, holes: element.h || [] } : null;
  }).filter(Boolean);
  const result = await planWorkerRequest(state.worker, {
    op: scissors ? "split" : "erase", aspect, path, radius, elements: candidates
  }, [], state.controller.signal);
  if (!result.changes.length) { editMessage(scissors ? "Линия должна пересечь элемент насквозь." : "Под кистью нет элемента."); return; }
  keepElementUndo(state);
  for (const { id, pieces } of result.changes) {
    const old = elements[id];
    if (old.id) state.changes.set(old.id, changeFor("zone", B.objs.get(old.id), null));
    else state.pieces = state.pieces.filter((piece) => piece !== old);
    for (const piece of pieces) state.pieces.push(elementPiece(state, piece.outer, old, piece.holes));
  }
  if (scissors) state.seams.push(line);
}

async function finishElements(state) {
  if (state.busy) return;
  closeElementPoints(state);
  if (!state.pieces.length && !state.changes.size) { cancelZone(); return; }
  const data = { ...fieldData(state.table.d), sheets: sheetsOf(state.table.d).map((sheet) =>
    sheet.id === state.sheet.id ? { ...sheet, seams: [...(sheet.seams || []), ...state.seams] } : sheet) };
  const changes = [...state.changes.values(), ...state.pieces.map((zone) => changeFor("zone", null, zone))];
  if (changes.length >= 1000) { editMessage("Сохраните разметку частями — за один раз можно сохранить до 999 элементов."); return; }
  if (await saveObject(state.table, "table", data, [], changes)) cancelZone();
}
