"use strict";

const resource = (name) => self.location.origin + self.location.pathname + "?asset=" + name;
importScripts(resource("fflate.js"), resource("kotlin-kotlin-stdlib.js"), resource("plan-worker.js"));
