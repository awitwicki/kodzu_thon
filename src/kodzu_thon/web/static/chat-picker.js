// Turns <select data-picker> into a type-to-filter list. The select stays in the form
// (hidden) and still carries the value, so without this script nothing changes.
// The CSP forbids inline styles: everything visual is a class in style.css.
(function () {
  "use strict";
  var counter = 0;

  function enhance(select) {
    var options = Array.prototype.map.call(select.options, function (o) {
      return { value: o.value, label: o.textContent.trim(), needle: o.textContent.trim().toLowerCase() };
    });
    var empty = options.filter(function (o) { return o.value === ""; })[0];
    var id = "picker-" + (++counter);

    var box = document.createElement("div");
    box.className = "picker";
    var input = document.createElement("input");
    input.type = "text";
    input.id = id;
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = empty ? empty.label : "";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-controls", id + "-list");
    var list = document.createElement("ul");
    list.id = id + "-list";
    list.setAttribute("role", "listbox");
    list.hidden = true;
    box.appendChild(input);
    box.appendChild(list);
    select.hidden = true;
    select.insertAdjacentElement("afterend", box);
    var label = select.closest("label");
    if (label) label.htmlFor = id;

    var shown = [];   // options currently listed
    var active = -1;  // index into `shown`

    function selectedLabel() {
      var o = select.options[select.selectedIndex];
      return o && o.value !== "" ? o.textContent.trim() : "";
    }

    function setActive(index) {
      active = index;
      Array.prototype.forEach.call(list.children, function (li, i) {
        li.classList.toggle("active", i === index);
        li.setAttribute("aria-selected", i === index ? "true" : "false");
      });
      var li = list.children[index];
      if (li && li.id) {
        input.setAttribute("aria-activedescendant", li.id);
        li.scrollIntoView({ block: "nearest" });
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function open(query) {
      var terms = query.toLowerCase().split(/\s+/).filter(Boolean);
      shown = options.filter(function (o) {
        return terms.every(function (t) { return o.needle.indexOf(t) !== -1; });
      });
      list.textContent = "";
      shown.forEach(function (o, i) {
        var li = document.createElement("li");
        li.id = id + "-opt-" + i;
        li.setAttribute("role", "option");
        li.textContent = o.label;
        if (o.value === select.value) li.classList.add("current");
        list.appendChild(li);
      });
      if (!shown.length) {
        var none = document.createElement("li");
        none.className = "none";
        none.textContent = "No chats match";
        list.appendChild(none);
      }
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      var current = -1;
      shown.forEach(function (o, i) { if (o.value === select.value) current = i; });
      // While typing, Enter takes the best match; when just opened, the current choice.
      setActive(terms.length ? (shown.length ? 0 : -1) : current);
    }

    function close() {
      list.hidden = true;
      active = -1;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    }

    function pick(option) {
      select.value = option.value;
      input.value = selectedLabel();
      close();
    }

    input.value = selectedLabel();

    input.addEventListener("focus", function () {
      input.select();
      open("");
    });
    input.addEventListener("click", function () {
      if (list.hidden) open("");
    });
    input.addEventListener("input", function () {
      open(input.value);
    });
    input.addEventListener("blur", function () {
      // Cleared text means "no chat filter"; anything else left unpicked is discarded.
      if (input.value.trim() === "" && empty) select.value = "";
      input.value = selectedLabel();
      close();
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (list.hidden) { open(""); return; }
        if (!shown.length) return;
        var step = e.key === "ArrowDown" ? 1 : -1;
        setActive((active + step + shown.length) % shown.length);
      } else if (e.key === "Enter") {
        if (list.hidden) return;  // closed: Enter submits the form as usual
        e.preventDefault();
        if (active >= 0) pick(shown[active]);
        else if (input.value.trim() === "" && empty) pick(empty);
      } else if (e.key === "Escape") {
        if (list.hidden) return;
        e.preventDefault();
        input.value = selectedLabel();
        close();
      }
    });
    // mousedown, not click: it fires before the input's blur closes the list.
    list.addEventListener("mousedown", function (e) {
      e.preventDefault();
      var li = e.target.closest("li[role=option]");
      if (!li) return;
      pick(shown[Array.prototype.indexOf.call(list.children, li)]);
    });
  }

  Array.prototype.forEach.call(document.querySelectorAll("select[data-picker]"), enhance);
})();
