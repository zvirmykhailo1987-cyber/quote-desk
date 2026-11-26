// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Mykhailo Zvir
// The only script of the console, and only on the page of a run in progress: it reads the event stream, lights the
// stations as the graph reaches them, adds one line per step, and reloads the page when the run stops.
(function () {
  "use strict";
  var box = document.getElementById("diretta");
  if (!box || !window.EventSource) return;
  var list = document.getElementById("passi");
  var source = new EventSource(box.dataset.url);

  function station(id) {
    return document.querySelector('[data-nodo="' + id + '"]');
  }
  function setState(el, state) {
    if (!el) return;
    el.dataset.stato = state;
  }
  source.addEventListener("passo", function (e) {
    var p = JSON.parse(e.data);
    var el = station(p.nodo);
    if (p.tipo === "inizio") setState(el, "run");
    if (p.tipo === "errore") setState(el, "err");
    if (p.tipo !== "fine") return;
    setState(el, "done");
    if (el) {
      var t = el.querySelector(".st-ms");
      if (t && p.ms !== null && p.ms >= 1) t.textContent = Math.round(p.ms) + " ms";
    }
    var li = document.createElement("li");
    var name = document.createElement("b");
    name.textContent = p.nome;
    li.appendChild(name);
    li.appendChild(document.createTextNode(p.note.length ? " " + p.note.join("; ") : ""));
    list.appendChild(li);
  });
  source.addEventListener("fine", function () {
    source.close();
    window.location.replace(window.location.pathname);
  });
})();
