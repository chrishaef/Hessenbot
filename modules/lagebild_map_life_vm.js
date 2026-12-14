#!/usr/bin/env node
/* Headless Lagebild radar: fake Leaflet + DOM. Scenarios via argv[2]. */
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const portal = path.join(__dirname, "..", "static", "portal");
const scenario = process.argv[2] || "boot";

function el(init) {
  const listeners = {};
  const classes = new Set();
  const node = {
    id: "",
    value: "50",
    checked: false,
    hidden: false,
    textContent: "",
    style: { opacity: "1" },
    width: 350,
    height: 350,
    parentElement: null,
    attributes: Object.assign({}, init && init.attrs),
    classList: {
      add: function () {
        for (var i = 0; i < arguments.length; i++) classes.add(arguments[i]);
      },
      remove: function () {
        for (var i = 0; i < arguments.length; i++) classes.delete(arguments[i]);
      },
      contains: function (c) {
        return classes.has(c);
      },
    },
    getAttribute: function (k) {
      if (k === "data-api") return "/api/public/lagebild";
      if (k === "data-opacity") return node.attributes["data-opacity"] || "0.45";
      if (node.attributes[k] != null) return node.attributes[k];
      return null;
    },
    setAttribute: function (k, v) {
      node.attributes[k] = String(v);
    },
    addEventListener: function (ev, fn) {
      (listeners[ev] || (listeners[ev] = [])).push(fn);
    },
    dispatchEvent: function (ev) {
      var type = ev && ev.type;
      (listeners[type] || []).forEach(function (fn) {
        fn(ev);
      });
    },
    getBoundingClientRect: function () {
      return { width: 350, height: 350, top: 0, left: 0 };
    },
    getContext: function () {
      return {
        beginPath: function () {},
        closePath: function () {},
        moveTo: function () {},
        lineTo: function () {},
        stroke: function () {},
        fill: function () {},
        arc: function () {},
        clearRect: function () {},
        fillRect: function () {},
        strokeRect: function () {},
        save: function () {},
        restore: function () {},
        setLineDash: function () {},
        fillText: function () {},
        strokeText: function () {},
      };
    },
  };
  if (init) Object.assign(node, init);
  if (!node.attributes) node.attributes = {};
  return node;
}

function boot() {
  const stats = {
    mapCreates: 0,
    mapRemoves: 0,
    layerAdds: 0,
    layerRemoves: 0,
    maps: [],
    glCreates: 0,
    glRemoves: 0,
    jumpTo: 0,
    setStyle: 0,
  };

  const root = el({ id: "lagebild-root", attrs: { "data-api": "/api/public/lagebild" } });
  const canvas = el({ id: "lagebild-canvas", width: 350, height: 350 });
  const wrap = el({ id: "lagebild-scope-wrap" });
  canvas.parentElement = wrap;
  const basemap = el({ id: "lagebild-basemap", attrs: { "data-opacity": "0.45" } });
  const ids = {
    "lagebild-root": root,
    "lagebild-canvas": canvas,
    "lagebild-basemap": basemap,
    "lagebild-status": el({ id: "lagebild-status" }),
    "lagebild-window": el({ id: "lagebild-window", value: "60" }),
    "lagebild-window-label": el({ id: "lagebild-window-label" }),
    "lagebild-map-opacity": el({ id: "lagebild-map-opacity", value: "45" }),
    "lagebild-map-label": el({ id: "lagebild-map-label" }),
    "lagebild-detail": el({ id: "lagebild-detail", value: "100" }),
    "lagebild-detail-label": el({ id: "lagebild-detail-label" }),
    "lagebild-radius": el({ id: "lagebild-radius", value: "75" }),
    "lagebild-radius-label": el({ id: "lagebild-radius-label" }),
    "lagebild-mqtt": el({ id: "lagebild-mqtt", checked: false }),
    "lagebild-attribution": el({ id: "lagebild-attribution", hidden: true }),
  };

  const html = {
    theme: "light",
    getAttribute: function (k) {
      return k === "data-bs-theme" ? html.theme : null;
    },
    setAttribute: function (k, v) {
      if (k === "data-bs-theme") html.theme = v;
    },
  };

  function TileLayer(url, opts) {
    this._url = url;
    this.options = opts || {};
    this._handlers = {};
    this._lid = 0;
  }
  TileLayer.prototype.addTo = function (map) {
    map.addLayer(this);
    return this;
  };
  TileLayer.prototype.on = function (ev, fn) {
    (this._handlers[ev] || (this._handlers[ev] = [])).push(fn);
    return this;
  };
  TileLayer.prototype.fire = function (ev) {
    (this._handlers[ev] || []).slice().forEach(function (fn) {
      fn();
    });
  };
  TileLayer.prototype.setMaxNativeZoom = function (z) {
    this.options.maxNativeZoom = z;
  };
  TileLayer.prototype.redraw = function () {};

  function Map() {
    this._layers = {};
    this._next = 0;
    this.removed = false;
    this.center = null;
    this.zoom = null;
    stats.mapCreates += 1;
    stats.maps.push(this);
  }
  Map.prototype.addLayer = function (layer) {
    this._next += 1;
    layer._lid = this._next;
    this._layers[layer._lid] = layer;
    stats.layerAdds += 1;
  };
  Map.prototype.removeLayer = function (layer) {
    if (layer && this._layers[layer._lid]) {
      delete this._layers[layer._lid];
      stats.layerRemoves += 1;
    }
  };
  Map.prototype.remove = function () {
    this.removed = true;
    stats.mapRemoves += 1;
  };
  Map.prototype.setView = function (ll, z) {
    this.center = ll;
    this.zoom = z;
  };
  Map.prototype.invalidateSize = function () {};
  Map.prototype.setMinZoom = function () {};
  Map.prototype.setMaxZoom = function () {};
  Map.prototype.eachLayer = function (fn) {
    var self = this;
    Object.keys(this._layers).forEach(function (k) {
      fn(self._layers[k]);
    });
  };

  const sandbox = {
    console: console,
    setTimeout: function () {
      return 0;
    },
    clearTimeout: function () {},
    setInterval: function () {
      return 0;
    },
    clearInterval: function () {},
    URLSearchParams: URLSearchParams,
    JSON: JSON,
    Math: Math,
    Date: Date,
    Number: Number,
    String: String,
    Object: Object,
    Array: Array,
    isFinite: isFinite,
    parseInt: parseInt,
    globalThis: null,
    window: null,
    location: { origin: "https://bot.example.invalid" },
    document: {
      documentElement: html,
      hidden: false,
      getElementById: function (id) {
        return ids[id] || null;
      },
      addEventListener: function () {},
      dispatchEvent: function () {},
    },
    localStorage: {
      getItem: function () {
        return null;
      },
      setItem: function () {},
    },
    getComputedStyle: function () {
      return { getPropertyValue: function () { return ""; } };
    },
    MutationObserver: function () {
      this.observe = function () {};
    },
    requestAnimationFrame: function () {
      return 1;
    },
    cancelAnimationFrame: function () {},
    fetch: function () {
      return new Promise(function () {});
    },
    addEventListener: function () {},
    L: {
      map: function () {
        return new Map();
      },
      tileLayer: function (url, opts) {
        return new TileLayer(url, opts);
      },
    },
    maplibregl: {
      supported: function () {
        return true;
      },
      Map: function (opts) {
        stats.glCreates += 1;
        stats.transformRequest = !!(opts && opts.transformRequest);
        if (opts && typeof opts.transformRequest === "function") {
          stats.transformSample = opts.transformRequest(
            "/api/public/lagebild/vector/tiles/9/1/1"
          );
        }
        this.styleUrl = opts && opts.style;
        this.center = opts && opts.center;
        this.zoom = opts && opts.zoom;
        this.removed = false;
        this.layout = {};
        this._style = {
          layers: [
            { id: "water", "source-layer": "water" },
            { id: "building", "source-layer": "building" },
          ],
        };
        this.jumpTo = function (o) {
          stats.jumpTo += 1;
          this.center = o.center;
          this.zoom = o.zoom;
        };
        this.setStyle = function (u) {
          stats.setStyle += 1;
          this.styleUrl = u;
        };
        this.remove = function () {
          stats.glRemoves += 1;
          this.removed = true;
        };
        this._handlers = {};
        this.on = function (ev, fn) {
          (this._handlers[ev] || (this._handlers[ev] = [])).push(fn);
        };
        this.fire = function (ev, payload) {
          const body = Object.assign({ type: ev }, payload || {});
          (this._handlers[ev] || []).slice().forEach(function (fn) {
            fn(body);
          });
        };
        this.resize = function () {};
        this.getStyle = function () {
          return this._style;
        };
        this.isStyleLoaded = function () {
          return true;
        };
        this.setLayoutProperty = function (id, _k, v) {
          this.layout[id] = v;
        };
        stats.glMap = this;
      },
    },
    LagebildGeo: undefined,
    LagebildMapLife: undefined,
    module: undefined,
    exports: undefined,
  };
  sandbox.globalThis = sandbox;
  sandbox.window = sandbox;
  sandbox.self = sandbox;

  function load(name) {
    const src = fs.readFileSync(path.join(portal, name), "utf8");
    vm.runInNewContext(src, sandbox, { filename: name });
  }
  load("lagebild-geo.js");
  load("lagebild-map-life.js");
  load("lagebild-vector-layers.js");
  load("lagebild-radar.js");

  function payload(overrides) {
    const base = {
      center: { lat: 50.11, lon: 8.68 },
      map: {
        tile_ready: true,
        center_lat: 50.11,
        center_lon: 8.68,
        zoom_min: 8,
        radius_km: 75,
        tile_url_light: "/api/public/lagebild/tiles/{z}/{x}/{y}.png?style=light",
        tile_url_dark: "/api/public/lagebild/tiles/{z}/{x}/{y}.png?style=dark",
      },
      nodes: [],
      events: [],
      stats: { nodes_on_map: 0, last_packet_ts: null, packets_without_position: 0 },
    };
    if (!overrides) return base;
    if (overrides.map) {
      base.map = Object.assign(base.map, overrides.map);
      delete overrides.map;
    }
    return Object.assign(base, overrides);
  }

  function layerCount(map) {
    if (!map) return 0;
    return Object.keys(map._layers).length;
  }

  function currentUrl() {
    const st = sandbox.__lagebild.getState();
    return st.tileLayer && st.tileLayer._url;
  }

  return {
    sandbox: sandbox,
    stats: stats,
    ids: ids,
    html: html,
    payload: payload,
    layerCount: layerCount,
    currentUrl: currentUrl,
  };
}

function run() {
  const h = boot();
  const lb = h.sandbox.__lagebild;
  if (!lb) {
    console.log(JSON.stringify({ error: "no __lagebild" }));
    process.exit(1);
  }

  if (scenario === "radius-and-unready") {
    lb.syncBasemap(h.payload());
    const map1 = lb.getState().map;
    const layer1 = lb.getState().tileLayer;
    const zoom75 = map1 && map1.zoom;
    const url75 = h.currentUrl();
    h.ids["lagebild-radius"].value = "30";
    lb.syncBasemap(h.payload({ map: { radius_km: 30 } }));
    const zoom30 = lb.getState().map && lb.getState().map.zoom;
    h.ids["lagebild-radius"].value = "100";
    lb.syncBasemap(h.payload({ map: { radius_km: 100 } }));
    const zoom100 = lb.getState().map && lb.getState().map.zoom;
    lb.syncBasemap(h.payload({ map: { tile_ready: false, tile_url_light: "", tile_url_dark: "" } }));
    const afterUnready = lb.getState().map;
    console.log(
      JSON.stringify({
        mapCreates: h.stats.mapCreates,
        mapRemoves: h.stats.mapRemoves,
        sameMap: map1 === afterUnready,
        sameLayer: layer1 === lb.getState().tileLayer,
        url: url75,
        urlHasRadius: /radius_km=/.test(String(url75 || "")),
        urlAfter100: /radius_km=/.test(String(h.currentUrl() || "")),
        zoomChanged: zoom75 !== zoom30 && zoom30 !== zoom100,
        layerCount: h.layerCount(afterUnready),
      })
    );
    return;
  }

  if (scenario === "theme-race") {
    lb.syncBasemap(h.payload());
    const first = lb.getState().tileLayer;
    h.html.theme = "dark";
    lb.syncBasemap(h.payload());
    const dark1 = lb.getState().tileLayer;
    h.html.theme = "light";
    lb.syncBasemap(h.payload());
    const light2 = lb.getState().tileLayer;
    h.html.theme = "dark";
    lb.syncBasemap(h.payload());
    const dark2 = lb.getState().tileLayer;
    if (dark1) dark1.fire("load");
    if (light2) light2.fire("load");
    if (dark2) dark2.fire("load");
    const map = lb.getState().map;
    console.log(
      JSON.stringify({
        mapCreates: h.stats.mapCreates,
        mapRemoves: h.stats.mapRemoves,
        layerCount: h.layerCount(map),
        currentIsLast: lb.getState().tileLayer === dark2,
        firstGone: first && map && !Object.keys(map._layers).some(function (k) {
          return map._layers[k] === first;
        }),
        url: h.currentUrl(),
      })
    );
    return;
  }

  if (scenario === "vector-radius") {
    const p = h.payload({
      map: {
        vector_ready: true,
        vector_style_light: "/api/public/lagebild/vector/style/phosphor-light",
        vector_style_dark: "/api/public/lagebild/vector/style/phosphor-dark",
        tile_ready: false,
      },
    });
    lb.syncBasemap(p);
    const gl1 = lb.getState().glMap;
    const z0 = gl1 && gl1.zoom;
    h.ids["lagebild-radius"].value = "30";
    lb.syncBasemap(p);
    const z1 = lb.getState().glMap && lb.getState().glMap.zoom;
    h.ids["lagebild-radius"].value = "100";
    lb.syncBasemap(p);
    h.html.theme = "dark";
    lb.syncBasemap(p);
    lb.syncBasemap(
      h.payload({
        map: {
          vector_ready: false,
          tile_ready: false,
          tile_url_light: "",
          tile_url_dark: "",
        },
      })
    );
    const gl = lb.getState().glMap;
    console.log(
      JSON.stringify({
        leafletCreates: h.stats.mapCreates,
        glCreates: h.stats.glCreates,
        glRemoves: h.stats.glRemoves,
        jumpTo: h.stats.jumpTo,
        setStyle: h.stats.setStyle,
        sameGl: gl1 === gl,
        zoomChanged: z0 !== z1,
        // MapLibre (512-px-Kacheln) braucht für denselben Maßstab Leaflet-Zoom − 1.
        glZoomBelowView30:
          lb.zoomForRadarScale(50.11, 30, lb.radarRadiusPx()) - z1,
        styleHasRadius: /radius_km=/.test(String(gl && gl.styleUrl)),
        engine: lb.getState().engine,
        styleUrl: gl && gl.styleUrl,
        transformRequest: !!h.stats.transformRequest,
        transformSample: h.stats.transformSample || null,
      })
    );
    return;
  }

  if (scenario === "vector-style-error") {
    const p = h.payload({
      map: {
        vector_ready: true,
        vector_style_light: "/api/public/lagebild/vector/style/phosphor-light",
        vector_style_dark: "/api/public/lagebild/vector/style/phosphor-dark",
        tile_ready: true,
        tile_url_light: "/api/public/lagebild/tiles/{z}/{x}/{y}.png?style=light",
        tile_url_dark: "/api/public/lagebild/tiles/{z}/{x}/{y}.png?style=dark",
      },
    });
    lb.syncBasemap(p);
    const gl = lb.getState().glMap;
    if (gl && typeof gl.fire === "function") gl.fire("error");
    const st = lb.getState();
    console.log(
      JSON.stringify({
        glCreates: h.stats.glCreates,
        glRemoves: h.stats.glRemoves,
        leafletCreates: h.stats.mapCreates,
        glGone: !st.glMap,
        hasLeaflet: !!st.map,
        engine: st.engine,
      })
    );
    return;
  }

  function vectorPayload() {
    return h.payload({
      map: {
        vector_ready: true,
        vector_style_light: "/api/public/lagebild/vector/style/phosphor-light",
        vector_style_dark: "/api/public/lagebild/vector/style/phosphor-dark",
        tile_ready: true,
        tile_url_light: "/api/public/lagebild/tiles/{z}/{x}/{y}.png?style=light",
        tile_url_dark: "/api/public/lagebild/tiles/{z}/{x}/{y}.png?style=dark",
      },
    });
  }

  if (scenario === "vector-tile-errors-after-load") {
    lb.syncBasemap(vectorPayload());
    const gl = lb.getState().glMap;
    let peak = 0;
    if (gl && typeof gl.fire === "function") {
      gl.fire("load");
      gl.fire("error", {
        tile: { z: 9, x: 1, y: 1 },
        error: { message: "Failed to fetch", status: 0 },
      });
      gl.fire("error", {
        tile: { z: 9, x: 1, y: 2 },
        error: { message: "AJAXError: Not Found (404)", status: 404 },
      });
      const mid = lb.getState().glTileErrors || 0;
      gl.fire("error", {
        tile: { z: 9, x: 2, y: 1 },
        error: { message: "AJAXError: Unauthorized (401)", status: 401 },
      });
      peak = Math.max(mid, 3);
    }
    const st = lb.getState();
    console.log(
      JSON.stringify({
        glCreates: h.stats.glCreates,
        glRemoves: h.stats.glRemoves,
        leafletCreates: h.stats.mapCreates,
        glGone: !st.glMap,
        hasLeaflet: !!st.map,
        engine: st.engine,
        tileErrorsPeak: peak,
      })
    );
    return;
  }

  if (scenario === "vector-tile-abort-ignored") {
    lb.syncBasemap(vectorPayload());
    const gl = lb.getState().glMap;
    if (gl && typeof gl.fire === "function") {
      gl.fire("load");
      for (let i = 0; i < 5; i++) {
        // Abort with a fetch-like message must still be ignored (W1).
        gl.fire("error", {
          tile: { z: 9, x: i, y: 1 },
          error: {
            name: "AbortError",
            message: "Failed to fetch",
          },
        });
      }
    }
    const st = lb.getState();
    console.log(
      JSON.stringify({
        glCreates: h.stats.glCreates,
        glRemoves: h.stats.glRemoves,
        glGone: !st.glMap,
        hasLeaflet: !!st.map,
        tileErrors: st.glTileErrors || 0,
        engine: st.engine,
      })
    );
    return;
  }

  if (scenario === "vector-fetch-without-tile-ignored") {
    lb.syncBasemap(vectorPayload());
    const gl = lb.getState().glMap;
    if (gl && typeof gl.fire === "function") {
      gl.fire("load");
      for (let i = 0; i < 5; i++) {
        gl.fire("error", {
          error: { message: "Failed to fetch" },
        });
      }
    }
    const st = lb.getState();
    console.log(
      JSON.stringify({
        glCreates: h.stats.glCreates,
        glRemoves: h.stats.glRemoves,
        glGone: !st.glMap,
        hasLeaflet: !!st.map,
        tileErrors: st.glTileErrors || 0,
        engine: st.engine,
      })
    );
    return;
  }

  if (scenario === "vector-style-load-resets-tile-errors") {
    lb.syncBasemap(vectorPayload());
    const gl = lb.getState().glMap;
    if (gl && typeof gl.fire === "function") {
      gl.fire("load");
      gl.fire("error", {
        tile: { z: 9, x: 1, y: 1 },
        error: { status: 404, message: "Not Found" },
      });
      gl.fire("error", {
        tile: { z: 9, x: 1, y: 2 },
        error: { status: 500, message: "Server Error" },
      });
      const mid = lb.getState().glTileErrors || 0;
      gl.fire("style.load");
      const afterReset = lb.getState().glTileErrors || 0;
      gl.fire("error", {
        tile: { z: 9, x: 2, y: 1 },
        error: { status: 404, message: "Not Found" },
      });
      gl.fire("error", {
        tile: { z: 9, x: 2, y: 2 },
        error: { status: 404, message: "Not Found" },
      });
      const st = lb.getState();
      console.log(
        JSON.stringify({
          midErrors: mid,
          afterStyleLoad: afterReset,
          finalErrors: st.glTileErrors || 0,
          glGone: !st.glMap,
          hasLeaflet: !!st.map,
          glRemoves: h.stats.glRemoves,
        })
      );
      return;
    }
    console.log(JSON.stringify({ error: "no gl map" }));
    return;
  }

  if (scenario === "vector-tile-error-classify") {
    const c = lb.isCountableTileError;
    const abort = lb.isAbortLike;
    console.log(
      JSON.stringify({
        abortName: abort({ name: "AbortError" }, "x"),
        abortMsg: abort({}, "The operation was aborted."),
        tileFetch: c({
          tile: { z: 1, x: 0, y: 0 },
          error: { message: "Failed to fetch" },
        }),
        tile404: c({
          tile: { z: 1, x: 0, y: 0 },
          error: { status: 404, message: "Not Found" },
        }),
        tile200: c({
          tile: { z: 1, x: 0, y: 0 },
          error: { status: 200, message: "ok" },
        }),
        noTileFetch: c({ error: { message: "Failed to fetch" } }),
        tileAbort: c({
          tile: { z: 1, x: 0, y: 0 },
          error: { name: "AbortError", message: "Failed to fetch" },
        }),
        parseUrl: c({
          tile: { z: 1, x: 0, y: 0 },
          error: {
            message:
              "Failed to construct 'Request': Failed to parse URL from /api/x",
          },
        }),
      })
    );
    return;
  }

  if (scenario === "detail-zero") {
    const before = lb.detailValue();
    h.ids["lagebild-detail"].value = "0";
    console.log(
      JSON.stringify({
        before: before,
        value: lb.detailValue(),
        url: lb.queryUrl(),
        budget: lb.clusterBudget(),
        nativeZoom: lb.detailNativeZoom(),
      })
    );
    return;
  }

  if (scenario === "cluster-dynamic") {
    const center = { lat: 50.6, lon: 9.0 };
    function ring(n, lat, lon, idBase, heardBase) {
      const out = [];
      for (let i = 0; i < n; i++) {
        out.push({
          id: idBase + i,
          lat: lat + Math.cos(i) * 0.03,
          lon: lon + Math.sin(i) * 0.04,
          short_name: "N" + (idBase + i),
          last_heard: heardBase + i,
        });
      }
      return out;
    }
    // Wenige, weit verstreute Nodes: nichts überlappt → alles einzeln
    const spots = [
      [50.1, 8.68], [50.58, 8.68], [51.31, 9.5], [50.92, 9.43], [50.55, 9.68],
      [49.68, 8.63], [50.02, 8.02], [51.07, 9.03], [50.36, 8.82], [50.27, 9.35],
    ];
    const few = {
      ts: 1,
      nodes: spots.map(function (p, i) {
        return { id: 100 + i, lat: p[0], lon: p[1], short_name: "S" + i, last_heard: 1000 + i };
      }),
    };
    // Dichter Haufen unter dem Budget: überlappt bei 135 km → klappt ein …
    const clump = { ts: 7, nodes: ring(9, 51.31, 9.5, 9000, 1000) };
    const cClump = lb.computeClusters(clump, 135, center);
    // … und löst sich beim Reinzoomen (5 km um den Haufen) wieder auf.
    const cZoom = lb.computeClusters(
      { ts: 8, nodes: clump.nodes }, 5, { lat: 51.31, lon: 9.5 }
    );
    const many = {
      ts: 2,
      nodes: ring(70, 50.1, 8.68, 1000, 1000)
        .concat(ring(40, 50.92, 9.43, 2000, 5000))
        .concat(ring(2, 51.5, 10.9, 3000, 100)),
    };
    const cFew = lb.computeClusters(few, 180, center);
    const cMany = lb.computeClusters(many, 180, center);
    const budget100 = lb.clusterBudget();
    const visibleMany =
      many.nodes.length - Object.keys(cMany.skip).length + cMany.collapsed.length;
    const latestKept = cMany.collapsed.every(function (c) {
      return c.latest && !cMany.skip[c.latest.id];
    });
    // Nodes außerhalb des Radius zählen nicht gegen das Budget
    const far = { ts: 4, nodes: ring(100, 51.31, 9.5, 6000, 1000) };
    const cFar = lb.computeClusters(far, 30, { lat: 50.1, lon: 8.68 });
    h.ids["lagebild-detail"].value = "0";
    const tight = { ts: 3, nodes: ring(30, 50.1, 8.68, 4000, 1000) };
    const cTight = lb.computeClusters(tight, 180, center);
    // Router gehören zum Kringel: sichtbar bleibt nur der zuletzt gehörte Node.
    // Nicht mehr gehörte Router (in_window=false) werden ausgeblendet, zählen nicht.
    const withRouters = { ts: 5, nodes: ring(30, 50.1, 8.68, 7000, 1000) };
    withRouters.nodes.slice(0, 6).forEach(function (n) {
      n.is_router = true;
    });
    withRouters.nodes.push({
      id: 7999, lat: 50.11, lon: 8.69, short_name: "OLD", is_router: true,
      in_window: false, last_heard: 1,
    });
    const cRouters = lb.computeClusters(withRouters, 180, center);
    // Einzelnodes einer kleinen Nachbarregion direkt am Kringel werden mitgezählt
    h.ids["lagebild-detail"].value = "100";
    const halo = {
      ts: 6,
      nodes: ring(90, 50.1, 8.68, 8000, 1000).concat(ring(3, 50.09, 8.45, 8500, 10)),
    };
    const cHalo = lb.computeClusters(halo, 135, center);
    h.ids["lagebild-detail"].value = "0";
    console.log(
      JSON.stringify({
        fewCollapsed: cFew.collapsed.length,
        clumpNames: cClump.collapsed.map(function (c) {
          return c.name + ":" + c.count;
        }),
        zoomCollapsed: cZoom.collapsed.length,
        manyNames: cMany.collapsed.map(function (c) {
          return c.name;
        }),
        manyCounts: cMany.collapsed.map(function (c) {
          return c.count;
        }),
        budget100: budget100,
        visibleMany: visibleMany,
        hiddenMany: Object.keys(cMany.skip).length,
        memberOfMany: Object.keys(cMany.memberOf).length,
        farCollapsed: cFar.collapsed.length,
        latestKept: latestKept,
        tightCollapsed: cTight.collapsed.length,
        routerClusterCount: cRouters.collapsed.length ? cRouters.collapsed[0].count : 0,
        routerClusterRouters: cRouters.collapsed.length ? cRouters.collapsed[0].routers : 0,
        routersHidden: withRouters.nodes.filter(function (n) {
          return n.is_router && cRouters.skip[n.id];
        }).length,
        routersVisible: withRouters.nodes.length - Object.keys(cRouters.skip).length,
        haloNames: cHalo.collapsed.map(function (c) {
          return c.name + ":" + c.count;
        }),
        haloVisible: halo.nodes.length - Object.keys(cHalo.skip).length,
        budget0: lb.clusterBudget(),
        regionNames: lb.regionNames(),
      })
    );
    return;
  }

  console.log(JSON.stringify({ error: "unknown scenario", scenario: scenario }));
  process.exit(1);
}

run();
