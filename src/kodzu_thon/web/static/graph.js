// /graph: zooming and panning of the picture, and a type-to-filter box over the chat list.
// Both are extras: the page is complete without this script.
// Zooming changes the SVG's viewBox attribute and the --unzoom custom property, which
// style.css uses to keep circles and text the same size on screen: zooming in moves things
// apart instead of blowing them up. The CSP forbids style attributes in the markup, not
// style changes made from a script. Everything else visual is a class in style.css.
(function () {
  "use strict";
  var MAX_ZOOM = 40;
  var NAMES_IN_VIEW = 40; // people's names show once no more than this many are in view
  var DRAG_THRESHOLD = 4; // px the pointer must travel before a press becomes a drag

  function zoomable(svg) {
    var base = svg.viewBox.baseVal;
    var full = { x: base.x, y: base.y, w: base.width, h: base.height };
    var view = { x: full.x, y: full.y, w: full.w, h: full.h };
    var namesAlways = svg.getAttribute("data-names") === "always";
    var dots = Array.prototype.map.call(svg.querySelectorAll("a.dot"), function (dot) {
      return { x: parseFloat(dot.getAttribute("data-x")), y: parseFloat(dot.getAttribute("data-y")) };
    });

    function showNames() {
      if (namesAlways) return;
      var inView = 0;
      for (var i = 0; i < dots.length && inView <= NAMES_IN_VIEW; i++) {
        var d = dots[i];
        if (d.x >= view.x && d.x <= view.x + view.w && d.y >= view.y && d.y <= view.y + view.h) inView++;
      }
      svg.classList.toggle("names", inView > 0 && inView <= NAMES_IN_VIEW);
    }

    function apply() {
      // Never further out than the whole picture, and never off its edges.
      view.w = Math.min(full.w, Math.max(full.w / MAX_ZOOM, view.w));
      view.h = view.w * full.h / full.w;
      view.x = Math.min(full.x + full.w - view.w, Math.max(full.x, view.x));
      view.y = Math.min(full.y + full.h - view.h, Math.max(full.y, view.y));
      svg.setAttribute("viewBox", [view.x, view.y, view.w, view.h].join(" "));
      svg.style.setProperty("--unzoom", String(view.w / full.w));
      showNames();
    }

    // Zooms by `factor` (> 1 is closer) keeping the point at (fx, fy) in place, both 0..1
    // across the visible picture.
    function zoom(factor, fx, fy) {
      var w = Math.min(full.w, Math.max(full.w / MAX_ZOOM, view.w / factor));
      var h = w * full.h / full.w;
      view.x += (view.w - w) * fx;
      view.y += (view.h - h) * fy;
      view.w = w;
      view.h = h;
      apply();
    }

    svg.addEventListener("wheel", function (event) {
      var box = svg.getBoundingClientRect();
      if (!box.width || !box.height) return;
      var closer = event.deltaY < 0;
      if (!closer && view.w >= full.w) return; // fully out: let the page scroll
      event.preventDefault();
      zoom(closer ? 1.2 : 1 / 1.2,
           (event.clientX - box.left) / box.width, (event.clientY - box.top) / box.height);
    }, { passive: false });

    var press = null;   // where the pointer went down, and the view at that moment
    var dragged = false;
    svg.addEventListener("pointerdown", function (event) {
      if (event.button !== 0) return;
      press = { id: event.pointerId, cx: event.clientX, cy: event.clientY, x: view.x, y: view.y };
      dragged = false;
    });
    svg.addEventListener("pointermove", function (event) {
      if (!press || event.pointerId !== press.id) return;
      var dx = event.clientX - press.cx, dy = event.clientY - press.cy;
      if (!dragged) {
        if (Math.abs(dx) < DRAG_THRESHOLD && Math.abs(dy) < DRAG_THRESHOLD) return;
        dragged = true;
        // Captured only now: capturing on press would swallow the click on a dot or chat.
        svg.setPointerCapture(press.id);
        svg.classList.add("dragging");
      }
      var box = svg.getBoundingClientRect();
      view.x = press.x - dx * view.w / box.width;
      view.y = press.y - dy * view.h / box.height;
      apply();
    });
    function release(event) {
      if (!press || event.pointerId !== press.id) return;
      press = null;
      svg.classList.remove("dragging");
    }
    svg.addEventListener("pointerup", release);
    svg.addEventListener("pointercancel", release);
    // The click that ends a drag must not follow the link under the pointer.
    svg.addEventListener("click", function (event) {
      if (dragged) { event.preventDefault(); event.stopPropagation(); dragged = false; }
    }, true);
    // Links are draggable by default, which would start a browser drag instead of a pan.
    svg.addEventListener("dragstart", function (event) { event.preventDefault(); });

    var bar = document.createElement("div");
    bar.className = "graph-zoom";
    [["+", "Zoom in", function () { zoom(1.5, 0.5, 0.5); }],
     ["−", "Zoom out", function () { zoom(1 / 1.5, 0.5, 0.5); }],
     ["Reset", "Show the whole graph", function () {
       view = { x: full.x, y: full.y, w: full.w, h: full.h };
       apply();
     }]].forEach(function (spec) {
      var button = document.createElement("button");
      button.type = "button";
      button.textContent = spec[0];
      button.title = spec[1];
      button.setAttribute("aria-label", spec[1]);
      button.addEventListener("click", spec[2]);
      bar.appendChild(button);
    });
    svg.insertAdjacentElement("afterend", bar);
    svg.classList.add("zoomable");
    showNames();
  }

  function filterable(list) {
    var labels = Array.prototype.slice.call(list.querySelectorAll("label"));
    var input = document.createElement("input");
    input.type = "search";
    input.className = "graph-filter";
    input.placeholder = "Filter chats…";
    input.autocomplete = "off";
    input.setAttribute("aria-label", "Filter the chat list");
    input.addEventListener("input", function () {
      var needle = input.value.trim().toLowerCase();
      labels.forEach(function (label) {
        // A ticked chat stays visible, so the choice is never hidden from its owner.
        var keep = !needle || label.querySelector("input").checked ||
          label.textContent.toLowerCase().indexOf(needle) !== -1;
        label.hidden = !keep;
      });
    });
    // Enter in the box must not submit the form with a half-made choice.
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter") event.preventDefault();
    });
    list.insertAdjacentElement("beforebegin", input);
  }

  Array.prototype.forEach.call(document.querySelectorAll("svg[data-zoom]"), zoomable);
  Array.prototype.forEach.call(document.querySelectorAll("[data-filter-list]"), filterable);
})();
