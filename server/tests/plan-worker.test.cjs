const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const { deflateSync } = require("node:zlib");

const root = path.resolve(__dirname, "..");
const compiled = path.join(root, "plan-engine/build/compileSync/js/main/productionExecutable/kotlin");

function planWorker() {
  let response;
  const context = vm.createContext({ postMessage(message) { response = message; } });
  vm.runInContext("self = globalThis", context);
  for (const file of [path.join(root, "node_modules/fflate/umd/index.js"),
    path.join(compiled, "kotlin-kotlin-stdlib.js"), path.join(compiled, "plan-worker.js")]) {
    vm.runInContext(fs.readFileSync(file, "utf8"), context, { filename: file });
  }
  return (request) => {
    context.onmessage({ data: request });
    assert.equal(response.error, undefined);
    return response;
  };
}

// Draw a compressed vector sheet with named CAD layers, exactly as the worker receives it from storage.
function planPdf(content, layers) {
  const stream = deflateSync(content);
  const streamId = 4 + layers.length;
  const properties = layers.map((_, index) => "/oc" + index + " " + (4 + index) + " 0 R").join(" ");
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 /MediaBox [0 0 600 400] >>",
    "<< /Type /Page /Parent 2 0 R /Resources << /Properties << " + properties + " >> >> /Contents " + streamId + " 0 R >>",
    ...layers.map((name) => "<< /Type /OCG /Name (" + name + ") >>"),
    Buffer.concat([Buffer.from("<< /Length " + stream.length + " /Filter /FlateDecode >>\nstream\n"), stream,
      Buffer.from("\nendstream")])
  ];
  const pdf = [Buffer.from("%PDF-1.7\n")];
  const offsets = [];
  let length = pdf[0].length;
  for (const [index, object] of objects.entries()) {
    offsets.push(length);
    const block = Buffer.concat([Buffer.from((index + 1) + " 0 obj\n"), Buffer.from(object), Buffer.from("\nendobj\n")]);
    length += block.length;
    pdf.push(block);
  }
  const rows = offsets.map((offset) => String(offset).padStart(10, "0") + " 00000 n \n").join("");
  pdf.push(Buffer.from("xref\n0 " + (objects.length + 1) + "\n0000000000 65535 f \n" + rows +
    "trailer\n<< /Size " + (objects.length + 1) + " /Root 1 0 R >>\nstartxref\n" + length + "\n%%EOF\n"));
  const data = Buffer.concat(pdf);
  return data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
}

test("browser worker finds walls and ignores dimension and opening layers", () => {
  const worker = planWorker();
  const layers = ["A-WALL-MCUT", "A-WALL-PATT", "A-DIMS", "A-DOOR"];
  const bytes = planPdf(`
    /OC /oc0 BDC 2 w 100 100 10 50 re S 200 100 10 50 re S
    300 200 m 340 200 l S 300 208 m 340 208 l S 300 200 m 300 208 l S
    360 200 m 400 200 l S 360 208 m 400 208 l S 400 200 m 400 208 l S
    0.2 w 150 300 20 8 re S EMC
    /OC /oc1 BDC 0.2 w 152 300 m 156 308 l S 155 300 m 159 308 l S
    158 300 m 162 308 l S 161 300 m 165 308 l S 164 300 m 168 308 l S EMC
    /OC /oc2 BDC 1 w 100 80 m 210 80 l S EMC
    /OC /oc3 BDC 2 w 342 200 m 346 200 l S 350 200 m 354 200 l S EMC
  `, layers);
  const loaded = worker({ op: "load", bytes, page: 0 });
  const enabled = Array.from(loaded.layers.filter((layer) => layer.auto), (layer) => layer.name);
  assert.deepEqual(enabled.sort(), layers.slice(0, 2).sort());
  const settings = { op: "find", crop: [0, 0, 1, 1], layers: enabled };
  const bearing = worker({ ...settings, mode: 0 });
  assert.equal(bearing.elements.length, 4);
  const partition = worker({ ...settings, mode: 1 });
  assert.equal(partition.elements.length, 1);
  assert.ok(partition.elements[0].outer.every((value) => value >= 0 && value <= 1));
});

test("browser worker keeps an opening and splits a slab at a zigzag seam", () => {
  const worker = planWorker();
  const layers = ["A-FLOR-OTLN", "A-DETL-GENF-OTLN", "A-WALL-MCUT", "S-BEAM-HDLN"];
  const seam = Array.from({ length: 57 }, (_, index) => (index % 2 ? 301 : 299) + " " + (60 + index * 5) + " l").join(" ");
  const bytes = planPdf(`
    /OC /oc0 BDC 1 w 50 50 500 300 re S 200 150 40 30 re S EMC
    /OC /oc2 BDC 0.5 w 420 250 50 40 re S 0 0 0 rg 420 250 m 470 250 l 420 290 l f EMC
    /OC /oc3 BDC 1 w 60 200 m 540 200 l S EMC
    /OC /oc1 BDC 0.12 w 300 60 m ${seam} S EMC
  `, layers);
  worker({ op: "load", bytes, page: 0 });
  const slab = worker({ op: "find", mode: 2, crop: [0, 0, 1, 1], layers: layers.slice(0, 3) });
  assert.equal(slab.elements.length, 2);
  assert.equal(slab.seams.length, 1);
  assert.ok(slab.elements.some((element) => element.holes.length));
});

test("browser worker creates a contour from a tap and cuts a saved element", () => {
  const worker = planWorker();
  const width = 120, height = 100;
  const bytes = new Uint8Array(width * height).fill(255);
  for (let y = 20; y <= 75; y++) {
    for (let x = 15; x <= 100; x++) {
      if (x === 15 || x === 100 || y === 20 || y === 75) bytes[y * width + x] = 0;
    }
  }
  worker({ op: "raster", width, height, bytes: bytes.buffer });
  const magic = worker({ op: "magic", x: 45, y: 43, gap: 3 });
  assert.equal(magic.leaked, false);
  assert.ok(magic.points.length >= 8);
  const element = { id: 0, outer: [0.1, 0.15, 0.9, 0.15, 0.9, 0.8, 0.1, 0.8], holes: [] };
  const split = worker({ op: "split", aspect: 0.7, path: [0.05, 0.5, 0.95, 0.5], elements: [element] });
  assert.equal(split.changes.length, 1);
  assert.equal(split.changes[0].pieces.length, 2);
  const cut = worker({ op: "erase", aspect: 0.7, path: [0.05, 0.5, 0.95, 0.5], radius: 0.04, elements: [element] });
  assert.equal(cut.changes.length, 1);
  assert.equal(cut.changes[0].pieces.length, 2);
});
