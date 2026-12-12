(function () {
  var state = { instances: [], selected: 0, editing: 0 };
  var list = document.getElementById("list");
  var notice = document.getElementById("notice");
  var dialog = document.getElementById("create");
  var form = document.getElementById("create-form");
  var imageBox = document.getElementById("image");
  var windows = {};

  function selected() {
    return state.instances.find(function (item) { return item.id === state.selected; }) || null;
  }

  function showNotice(text) {
    notice.hidden = !text;
    notice.textContent = text || "";
  }

  function post(url, fields) {
    var body = new URLSearchParams();
    Object.keys(fields || {}).forEach(function (key) { body.set(key, String(fields[key])); });
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: body
    }).then(function (response) { return response.json(); });
  }

  function openDevice(item) {
    if (!item) return;
    var features = "popup=yes,width=440,height=860,menubar=no,toolbar=no,location=no,status=no";
    var existing = windows[item.id];
    if (existing && !existing.closed) {
      existing.focus();
      return;
    }
    windows[item.id] = window.open("/escritorio/ventana?id=" + item.id, "android-" + item.id, features);
  }

  function gearSvg() {
    return '<svg viewBox="0 0 20 20" aria-hidden="true"><path fill="currentColor" d="M8.1 2.2h3.8l.4 1.7a5.5 5.5 0 0 1 1.5.9l1.6-.7 2.7 2.7-.7 1.6c.4.5.7 1 .9 1.5l1.7.4v3.8l-1.7.4a5.5 5.5 0 0 1-.9 1.5l.7 1.6-2.7 2.7-1.6-.7a5.5 5.5 0 0 1-1.5.9l-.4 1.7H8.1l-.4-1.7a5.5 5.5 0 0 1-1.5-.9l-1.6.7-2.7-2.7.7-1.6a5.5 5.5 0 0 1-.9-1.5l-1.7-.4V8.1l1.7-.4c.2-.5.5-1 .9-1.5l-.7-1.6 2.7-2.7 1.6.7c.5-.4 1-.7 1.5-.9l.4-1.7zM10 12.4a2.4 2.4 0 1 0 0-4.8 2.4 2.4 0 0 0 0 4.8z"/></svg>';
  }

  function render() {
    if (!state.instances.length) {
      list.innerHTML = '<p class="empty">Todavía no hay Android.</p>';
      return;
    }
    if (!selected()) state.selected = state.instances[0].id;
    list.innerHTML = "";
    state.instances.forEach(function (item) {
      var row = document.createElement("div");
      row.className = "item" + (item.running ? " on" : "") + (item.id === state.selected ? " active" : "");
      var open = document.createElement("button");
      open.type = "button";
      open.className = "open";
      open.innerHTML = '<i class="dot"></i><strong></strong><span></span>';
      open.querySelector("strong").textContent = item.name;
      open.querySelector("span").textContent = item.status;
      open.addEventListener("click", function () {
        state.selected = item.id;
        render();
      });
      open.addEventListener("dblclick", function () { openDevice(item); });
      var gear = document.createElement("button");
      gear.type = "button";
      gear.className = "gear";
      gear.title = "Editar " + item.name;
      gear.setAttribute("aria-label", "Editar " + item.name);
      gear.innerHTML = gearSvg();
      gear.addEventListener("click", function (event) {
        event.stopPropagation();
        state.selected = item.id;
        state.editing = item.id;
        document.getElementById("form-title").textContent = "Editar " + item.name;
        form.elements.name.value = item.name;
        form.elements.memory_mb.value = item.memory_mb;
        form.elements.cpu.value = item.cpu;
        form.elements.width.value = item.width;
        form.elements.height.value = item.height;
        if (imageBox.querySelector('option[value="' + item.image + '"]')) imageBox.value = item.image;
        dialog.showModal();
      });
      row.appendChild(open);
      row.appendChild(gear);
      list.appendChild(row);
    });
  }

  function load() {
    return fetch("/api/escritorio/estado", { cache: "no-store" }).then(function (response) {
      return response.json();
    }).then(function (data) {
      if (!data || data.ok === false) return;
      state.instances = data.instances || [];
      if (!imageBox.options.length) {
        (data.images || []).forEach(function (image) {
          var option = document.createElement("option");
          option.value = image.id;
          option.textContent = image.label;
          imageBox.appendChild(option);
        });
        if (imageBox.options.length) imageBox.selectedIndex = 0;
      }
      render();
    });
  }

  function power(action) {
    var item = selected();
    if (!item) return;
    post("/api/escritorio/instancias/" + item.id + "/energia", { action: action }).then(function (data) {
      if (data && data.message && data.ok === false) showNotice(data.message);
      else showNotice("");
      if (action === "start" || action === "restart") openDevice(item);
      load();
    });
  }

  document.getElementById("btn-start").addEventListener("click", function () { power("start"); });
  document.getElementById("btn-stop").addEventListener("click", function () { power("stop"); });
  document.getElementById("btn-restart").addEventListener("click", function () { power("restart"); });
  document.getElementById("btn-new").addEventListener("click", function () {
    state.editing = 0;
    document.getElementById("form-title").textContent = "Nuevo Android";
    form.reset();
    form.elements.memory_mb.value = "1536";
    form.elements.cpu.value = "1";
    form.elements.width.value = "720";
    form.elements.height.value = "1280";
    dialog.showModal();
  });
  document.getElementById("create-cancel").addEventListener("click", function () { dialog.close(); });
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var data = new FormData(form);
    var fields = {
      name: data.get("name") || "",
      image: data.get("image") || "",
      memory_mb: data.get("memory_mb") || "1536",
      cpu: data.get("cpu") || "1",
      width: data.get("width") || "720",
      height: data.get("height") || "1280"
    };
    var url = state.editing
      ? "/api/escritorio/instancias/" + state.editing + "/editar"
      : "/api/escritorio/instancias";
    post(url, fields).then(function (result) {
      if (!result) return;
      if (!result.ok) {
        showNotice(result.message || "No se pudo guardar.");
        return;
      }
      dialog.close();
      state.selected = result.id;
      showNotice("");
      load();
    });
  });

  load();
  window.setInterval(load, 5000);
})();
