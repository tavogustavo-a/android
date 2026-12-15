(function () {
  var navToggle = document.querySelector("[data-nav-toggle]");
  if (navToggle) {
    var open = false;
    try { open = localStorage.getItem("nav-open") === "si"; } catch (error) { open = false; }
    function applyNav(next) {
      document.body.classList.toggle("nav-open", next);
      navToggle.setAttribute("aria-expanded", next ? "true" : "false");
    }
    applyNav(open);
    navToggle.addEventListener("click", function () {
      open = !document.body.classList.contains("nav-open");
      applyNav(open);
      try { localStorage.setItem("nav-open", open ? "si" : ""); } catch (error) { /* el menú sigue en esta página */ }
    });
  }

  var boardChoice = document.querySelector("[data-board-choice]");
  var boardNew = document.getElementById("board-new");
  if (boardChoice && boardNew) {
    var syncBoard = function () { boardNew.hidden = boardChoice.value !== "nueva"; };
    boardChoice.addEventListener("change", syncBoard);
    syncBoard();
  }

  document.querySelectorAll("[data-range-out]").forEach(function (input) {
    var out = document.getElementById(input.getAttribute("data-range-out"));
    function paint() {
      if (!out) return;
      out.textContent = input.value + (input.getAttribute("data-suffix") || "");
    }
    input.addEventListener("input", paint);
    paint();
  });
  document.querySelectorAll("[data-fill-range]").forEach(function (row) {
    var name = row.getAttribute("data-fill-range");
    var form = row.closest("form");
    var input = form ? form.querySelector('[name="' + name + '"]') : null;
    if (!input) return;
    row.querySelectorAll("[data-val]").forEach(function (button) {
      button.addEventListener("click", function () {
        input.value = button.getAttribute("data-val");
        input.dispatchEvent(new Event("input"));
      });
    });
  });
  document.querySelectorAll("[data-fill-size]").forEach(function (row) {
    var form = row.closest("form");
    if (!form) return;
    row.querySelectorAll("[data-width]").forEach(function (button) {
      button.addEventListener("click", function () {
        var width = form.querySelector('[name="width"]');
        var height = form.querySelector('[name="height"]');
        if (width) width.value = button.getAttribute("data-width");
        if (height) height.value = button.getAttribute("data-height");
      });
    });
  });

  document.querySelectorAll("[data-confirm]").forEach(function (node) {
    node.addEventListener(node.tagName === "FORM" ? "submit" : "click", function (event) {
      if (!window.confirm(node.getAttribute("data-confirm") || "")) event.preventDefault();
    });
  });

  document.querySelectorAll("[data-board]").forEach(function (board) {
    var hasTodo = !!board.querySelector("[data-set-view='todo']");
    var scope = "pantallas";
    var asList = false;
    if (hasTodo) {
      try {
        scope = localStorage.getItem("dispositivos-scope") || "pantallas";
        asList = localStorage.getItem("dispositivos-lista") === "si";
      } catch (error) {
        scope = "pantallas";
        asList = false;
      }
      if (scope !== "todo") scope = "pantallas";
    } else {
      try { scope = localStorage.getItem("entornos-view") || "pantallas"; } catch (error) { scope = "pantallas"; }
      if (scope !== "lista" && scope !== "todo") scope = "pantallas";
    }
    function apply() {
      var view = hasTodo ? scope : scope;
      board.classList.toggle("view-lista", hasTodo ? asList : view === "lista");
      board.classList.toggle("view-todo", view === "todo");
      board.classList.toggle("view-pantallas", hasTodo ? view !== "todo" : view !== "lista" && view !== "todo");
      board.querySelectorAll("[data-set-view]").forEach(function (button) {
        var name = button.getAttribute("data-set-view");
        var selected = name === "lista" ? (hasTodo ? asList : view === "lista") : name === view;
        button.setAttribute("aria-selected", selected ? "true" : "false");
      });
    }
    function remember() {
      try {
        if (hasTodo) {
          localStorage.setItem("dispositivos-scope", scope);
          localStorage.setItem("dispositivos-lista", asList ? "si" : "");
        } else {
          localStorage.setItem("entornos-view", scope);
        }
      } catch (error) { /* la vista sigue en esta página */ }
    }
    apply();
    board.querySelectorAll("[data-set-view]").forEach(function (button) {
      button.addEventListener("click", function () {
        var view = button.getAttribute("data-set-view");
        if (hasTodo && view === "lista") asList = !asList;
        else if (hasTodo) scope = view === "todo" ? "todo" : "pantallas";
        else scope = view;
        apply();
        remember();
      });
    });
  });

  document.querySelectorAll("[data-open]").forEach(function (button) {
    button.addEventListener("click", function () {
      var modal = document.getElementById(button.getAttribute("data-open"));
      if (modal) modal.classList.remove("is-hidden");
    });
  });
  document.querySelectorAll("[data-close]").forEach(function (button) {
    button.addEventListener("click", function () {
      var modal = button.closest(".modal");
      if (modal) modal.classList.add("is-hidden");
    });
  });
  document.querySelectorAll(".modal").forEach(function (modal) {
    modal.addEventListener("click", function (event) {
      if (event.target === modal) modal.classList.add("is-hidden");
    });
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    document.querySelectorAll(".modal:not(.is-hidden)").forEach(function (modal) {
      modal.classList.add("is-hidden");
    });
  });
  document.querySelectorAll("[data-toggle-pass]").forEach(function (button) {
    button.addEventListener("click", function () {
      var input = button.parentElement.querySelector("input");
      if (!input) return;
      var showing = input.type === "password";
      input.type = showing ? "text" : "password";
      button.classList.toggle("is-open", showing);
      button.setAttribute("aria-label", showing ? "Ocultar contraseña" : "Mostrar contraseña");
    });
  });
  document.querySelectorAll("[data-edit-user]").forEach(function (button) {
    button.addEventListener("click", function () {
      var modal = document.getElementById("editUserModal");
      var form = modal.querySelector("form");
      form.action = "/usuarios/" + button.getAttribute("data-id") + "/editar";
      modal.querySelector("#editUserTitle").textContent = "Editar " + button.getAttribute("data-username");
      form.querySelector("[data-edit-role]").value = button.getAttribute("data-role") || "operator";
      form.querySelector("[data-edit-active]").checked = button.getAttribute("data-active") === "si";
      form.querySelector("[data-edit-email]").value = button.getAttribute("data-email") || "";
      form.querySelector("[data-edit-twofa]").checked = button.getAttribute("data-twofa") === "si";
      form.querySelector("[name=password]").value = "";
      var allowed = (button.getAttribute("data-devices") || "").split(",");
      form.querySelectorAll("[data-edit-device]").forEach(function (box) {
        box.checked = allowed.indexOf(box.value) !== -1;
      });
      var folders = (button.getAttribute("data-folders") || "").split(",");
      form.querySelectorAll("[data-edit-folder]").forEach(function (box) {
        box.checked = folders.indexOf(box.value) !== -1;
      });
      form.querySelector("[data-edit-role]").dispatchEvent(new Event("change"));
      modal.classList.remove("is-hidden");
    });
  });
  document.querySelectorAll("[data-delete-user]").forEach(function (button) {
    button.addEventListener("click", function () {
      var modal = document.getElementById("deleteUserModal");
      modal.querySelector("form").action = "/usuarios/" + button.getAttribute("data-id") + "/eliminar";
      modal.querySelector("[data-delete-name]").textContent = button.getAttribute("data-username");
      modal.classList.remove("is-hidden");
    });
  });

  var gearMenu = document.getElementById("gearMenu");
  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }
  function powerKind(url) {
    if (!url) return "";
    if (url.indexOf("/reconstruir") !== -1 || url.indexOf("/recursos") !== -1 || url.indexOf("/imagen") !== -1) return "rebuild";
    if (url.indexOf("/reiniciar") !== -1) return "restart";
    if (url.indexOf("/detener") !== -1) return "stop";
    if (url.indexOf("/iniciar") !== -1) return "start";
    return "";
  }
  var powerLabels = {
    start: "Iniciando",
    stop: "Apagando",
    restart: "Reiniciando",
    rebuild: "Reconstruyendo"
  };
  function linesOf(id) {
    return document.querySelectorAll('.device-line[data-id="' + id + '"]');
  }
  function setDetailBusy(kind) {
    var text = powerLabels[kind] || "Espera";
    var banner = document.querySelector("[data-job-note]");
    if (banner) banner.hidden = true;
    var pill = document.querySelector("[data-status]");
    if (pill) pill.textContent = text;
    var root = document.querySelector("[data-live]");
    if (root) {
      root.classList.add("is-cold-boot");
      var live = root.querySelector(".live-screen");
      if (live) live.hidden = true;
      var label = root.querySelector("[data-boot-label]");
      if (label) label.textContent = text + "…";
      var pct = root.querySelector("[data-boot-pct]");
      if (pct) pct.textContent = "";
      var meta = document.querySelector(".device-meta time");
      if (meta) meta.textContent = text.toLowerCase();
    }
  }
  function setLineBusy(id, kind) {
    var text = powerLabels[kind] || "Espera";
    var banner = document.querySelector("[data-line-banner]");
    if (banner) {
      banner.hidden = true;
      banner.textContent = "";
    }
    linesOf(id).forEach(function (line) {
      line.classList.remove("is-on", "is-off", "is-boot", "is-starting", "is-stopping");
      line.classList.add("is-busy");
      line.classList.add(kind === "stop" ? "is-stopping" : "is-starting");
      var state = line.querySelector("[data-line-state]");
      if (state) {
        state.hidden = false;
        state.textContent = text;
      }
      var spin = line.querySelector(".device-line-spin");
      var phone = line.querySelector(".device-line-phone");
      if (spin) spin.hidden = false;
      if (phone) phone.hidden = true;
      var gear = line.querySelector("[data-gear]");
      if (gear && kind === "stop") gear.setAttribute("data-running", "");
      if (gear && kind !== "stop") gear.setAttribute("data-running", "si");
    });
  }
  function setLineIdle(id, on) {
    var banner = document.querySelector("[data-line-banner]");
    if (banner) {
      banner.hidden = true;
      banner.textContent = "";
    }
    linesOf(id).forEach(function (line) {
      line.classList.remove("is-on", "is-off", "is-boot", "is-busy", "is-starting", "is-stopping");
      line.classList.add(on ? "is-on" : "is-off");
      var state = line.querySelector("[data-line-state]");
      if (state) {
        state.hidden = true;
        state.textContent = "";
      }
      var spin = line.querySelector(".device-line-spin");
      var phone = line.querySelector(".device-line-phone");
      if (spin) spin.hidden = true;
      if (phone) phone.hidden = false;
      var gear = line.querySelector("[data-gear]");
      if (gear) gear.setAttribute("data-running", on ? "si" : "");
    });
  }
  function pollLine(id) {
    fetch("/api/instancias/" + id + "/estado", { headers: { Accept: "application/json" } })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        if (!data) return;
        var job = data.job || "";
        var running = data.status === "running";
        if (job || data.db_status === "iniciando") {
          var kind = job === "stop" ? "stop" : job === "restart" ? "restart" : job === "rebuild" ? "rebuild" : "start";
          setLineBusy(id, kind);
          setDetailBusy(kind);
          window.setTimeout(function () { pollLine(id); }, 2000);
          return;
        }
        setLineIdle(id, running);
        var liveRoot = document.querySelector('[data-live="' + id + '"]');
        if (liveRoot && typeof liveRoot._setScreen === "function") liveRoot._setScreen(running);
        var jobNote = document.querySelector("[data-job-note]");
        if (jobNote) jobNote.hidden = true;
      })
      .catch(function () {
        window.setTimeout(function () { pollLine(id); }, 4000);
      });
  }
  function powerFetch(url) {
    var parts = (url || "").split("/");
    var id = parts[2];
    var kind = powerKind(url);
    if (id) setLineBusy(id, kind);
    setDetailBusy(kind);
    if (gearMenu) gearMenu.classList.add("is-hidden");
    var body = new FormData();
    body.append("csrf", csrfToken());
    fetch(url, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { Accept: "application/json" }
    })
      .then(function (response) { return response.json().catch(function () { return {}; }); })
      .then(function (data) {
        if (!data || data.ok === false) {
          if (id) setLineIdle(id, kind !== "start");
          return;
        }
        if (id) pollLine(id);
      })
      .catch(function () {
        if (id) pollLine(id);
      });
  }
  function showPowerWait(kind) {
    setDetailBusy(kind);
    var match = location.pathname.match(/\/instancias\/(\d+)/);
    if (match) setLineBusy(match[1], kind);
  }
  function hidePowerWait() {}
  document.querySelectorAll(".device-line.is-boot, .device-line.is-stopping, .device-line.is-busy").forEach(function (line) {
    var id = line.getAttribute("data-id");
    if (id) pollLine(id);
  });
  function postAction(url) {
    if (powerKind(url)) {
      powerFetch(url);
      return;
    }
    var form = document.createElement("form");
    form.method = "post";
    form.action = url;
    var input = document.createElement("input");
    input.type = "hidden";
    input.name = "csrf";
    input.value = csrfToken();
    form.appendChild(input);
    document.body.appendChild(form);
    form.submit();
  }
  document.querySelectorAll("select[name='role']").forEach(function (select) {
    function syncDevices() {
      var admin = select.value === "admin";
      if (!select.form) return;
      select.form.querySelectorAll("[data-operator-only]").forEach(function (box) {
        box.hidden = admin;
      });
    }
    select.addEventListener("change", syncDevices);
    syncDevices();
  });

  document.querySelectorAll("[data-edit-proxy]").forEach(function (button) {
    button.addEventListener("click", function () {
      var modal = document.getElementById("editProxyModal");
      var form = modal.querySelector("form");
      form.action = "/proxys/" + button.getAttribute("data-id") + "/editar";
      form.querySelector("[data-proxy-label]").value = button.getAttribute("data-label") || "";
      form.querySelector("[data-proxy-line]").value = button.getAttribute("data-line") || "";
      modal.classList.remove("is-hidden");
    });
  });
  document.querySelectorAll("[data-test-proxy]").forEach(function (button) {
    button.addEventListener("click", function () {
      var id = button.getAttribute("data-test-proxy");
      var row = document.querySelector('[data-proxy-row="' + id + '"] [data-proxy-result]');
      var previous = button.textContent;
      button.disabled = true;
      button.textContent = "Probando…";
      if (row) row.textContent = "Probando…";
      var body = new FormData();
      body.append("csrf", csrfToken());
      fetch("/proxys/" + id + "/probar", { method: "POST", body: body, headers: { "Accept": "application/json" } })
        .then(function (response) { return response.json(); })
        .then(function (data) {
          if (!row) return;
          if (data.ok) {
            row.textContent = (data.flag ? data.flag + " " : "") + (data.country || data.country_code || "País desconocido") + (data.ip ? " · " + data.ip : "");
          } else {
            row.textContent = data.message || "No se pudo probar el proxy.";
          }
        })
        .catch(function () {
          if (row) row.textContent = "No se pudo probar el proxy.";
        })
        .finally(function () {
          button.disabled = false;
          button.textContent = previous;
        });
    });
  });

  function openProxyAssign(id, chosen) {
    var proxyModal = document.getElementById("proxyAssignModal");
    var proxyForm = document.getElementById("proxyAssignForm");
    if (proxyForm) {
      proxyForm.action = "/instancias/" + id + "/proxy";
      var next = proxyForm.querySelector("[name='next_url']");
      if (next) next.value = location.pathname + location.search;
      proxyForm.querySelectorAll("[name='proxy_id']").forEach(function (radio) {
        radio.checked = radio.value === chosen;
      });
    }
    if (proxyModal) proxyModal.classList.remove("is-hidden");
  }
  document.querySelectorAll("[data-open-proxy]").forEach(function (button) {
    button.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();
      openProxyAssign(button.getAttribute("data-id"), button.getAttribute("data-proxy") || "");
    });
  });
  document.querySelectorAll("[data-gear]").forEach(function (button) {
    button.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();
      if (!gearMenu) return;
      var id = button.getAttribute("data-id");
      var running = button.getAttribute("data-running") === "si";
      var admin = button.getAttribute("data-admin") === "si";
      gearMenu.setAttribute("data-device-name", button.getAttribute("data-name") || "");
      var power = gearMenu.querySelector("[data-gear-action='power']");
      var restart = gearMenu.querySelector("[data-gear-action='restart']");
      var edit = gearMenu.querySelector("[data-gear-action='edit']");
      var remove = gearMenu.querySelector("[data-gear-action='delete']");
      var move = gearMenu.querySelector("[data-gear-action='move']");
      power.textContent = running ? "Detener" : "Iniciar";
      power.setAttribute("data-url", "/instancias/" + id + (running ? "/detener" : "/iniciar"));
      restart.setAttribute("data-url", "/instancias/" + id + "/reiniciar");
      if (edit) {
        edit.hidden = !admin;
        edit.setAttribute("href", "/instancias/" + id + "/editar");
      }
      if (move) {
        move.hidden = !admin || !document.getElementById("moveFolderModal");
        move.setAttribute("data-url", "/instancias/" + id + "/carpeta");
      }
      var proxyItem = gearMenu.querySelector("[data-gear-action='proxy']");
      if (proxyItem) {
        proxyItem.hidden = !admin || !document.getElementById("proxyAssignModal");
        proxyItem.setAttribute("data-url", "/instancias/" + id + "/proxy");
        proxyItem.setAttribute("data-id", id);
        proxyItem.setAttribute("data-chosen", button.getAttribute("data-proxy") || "");
      }
      if (remove) remove.hidden = !admin;
      if (remove) remove.setAttribute("data-url", "/instancias/" + id + "/eliminar");
      gearMenu.classList.remove("is-hidden");
      var width = gearMenu.offsetWidth || 180;
      var height = gearMenu.offsetHeight || 200;
      var box = button.getBoundingClientRect();
      var x = Math.max(8, Math.min(box.right - width, window.innerWidth - width - 8));
      var y = Math.max(8, Math.min(box.bottom + 6, window.innerHeight - height - 8));
      gearMenu.style.left = x + "px";
      gearMenu.style.top = y + "px";
    });
  });
  if (gearMenu) {
    gearMenu.querySelectorAll("[data-gear-action]").forEach(function (item) {
      item.addEventListener("click", function (event) {
        var action = item.getAttribute("data-gear-action");
        if (action === "edit") {
          gearMenu.classList.add("is-hidden");
          return;
        }
        event.preventDefault();
        event.stopPropagation();
        if (action === "proxy") {
          openProxyAssign(item.getAttribute("data-id"), item.getAttribute("data-chosen") || "");
          gearMenu.classList.add("is-hidden");
          return;
        }
        if (action === "move") {
          var moveModal = document.getElementById("moveFolderModal");
          var moveForm = document.getElementById("moveFolderForm");
          if (moveForm) moveForm.action = item.getAttribute("data-url");
          if (moveModal) moveModal.classList.remove("is-hidden");
          gearMenu.classList.add("is-hidden");
          return;
        }
        if (action === "delete") {
          var modal = document.getElementById("gearDeleteModal");
          var form = document.getElementById("gearDeleteForm");
          var url = item.getAttribute("data-url") || "";
          var name = gearMenu.getAttribute("data-device-name") || "este teléfono";
          if (form) form.action = url;
          if (modal) {
            var label = modal.querySelector("[data-delete-name]");
            if (label) label.textContent = name;
            modal.classList.remove("is-hidden");
          }
          gearMenu.classList.add("is-hidden");
          return;
        }
        postAction(item.getAttribute("data-url"));
        gearMenu.classList.add("is-hidden");
      });
    });
    gearMenu.addEventListener("click", function (event) { event.stopPropagation(); });
    document.addEventListener("click", function () { gearMenu.classList.add("is-hidden"); });
  }

  document.querySelectorAll("[data-context]").forEach(function (root) {
    var menu = document.getElementById("deviceMenu");
    if (!menu) return;
    root.addEventListener("contextmenu", function (event) {
      event.preventDefault();
      menu.classList.remove("is-hidden");
      var width = menu.offsetWidth || 180;
      var height = menu.offsetHeight || 180;
      var x = Math.max(8, Math.min(event.clientX, window.innerWidth - width - 8));
      var y = Math.max(8, Math.min(event.clientY, window.innerHeight - height - 8));
      menu.style.left = x + "px";
      menu.style.top = y + "px";
    });
    document.addEventListener("click", function () { menu.classList.add("is-hidden"); });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") menu.classList.add("is-hidden");
    });
    menu.querySelectorAll("[data-submit]").forEach(function (button) {
      button.addEventListener("click", function () {
        var form = document.getElementById(button.getAttribute("data-submit"));
        if (!form) return;
        var kind = powerKind(form.getAttribute("action") || "");
        form.submit();
      });
    });
  });

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || form.tagName !== "FORM") return;
    var action = form.getAttribute("action") || "";
    if (/\/instancias\/\d+\/eliminar\/?$/.test(action)) {
      event.preventDefault();
      if (form.getAttribute("data-busy") === "si") return;
      form.setAttribute("data-busy", "si");
      var modal = form.closest(".modal");
      if (modal) modal.classList.add("is-hidden");
      var idMatch = action.match(/\/instancias\/(\d+)\/eliminar/);
      var id = idMatch ? idMatch[1] : "";
      fetch(action, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        headers: { Accept: "application/json" }
      })
        .then(function (response) { return response.json().catch(function () { return {}; }); })
        .then(function (data) {
          form.removeAttribute("data-busy");
          if (id) {
            document.querySelectorAll('.device-line[data-id="' + id + '"]').forEach(function (line) {
              line.remove();
            });
          }
          if (location.pathname.indexOf("/instancias/") === 0 && location.pathname.split("/").length > 2) {
            location.href = (data && data.redirect) || "/instancias";
          }
        })
        .catch(function () {
          form.removeAttribute("data-busy");
          location.href = "/instancias";
        });
      return;
    }
    var kind = powerKind(action);
    if (!kind) return;
    event.preventDefault();
    if (form.getAttribute("data-busy") === "si") return;
    form.setAttribute("data-busy", "si");
    showPowerWait(kind);
    var body = new FormData(form);
    fetch(form.action, {
      method: "POST",
      body: body,
      credentials: "same-origin",
      headers: { Accept: "application/json" }
    })
      .then(function (response) { return response.json().catch(function () { return {}; }); })
      .then(function (data) {
        form.removeAttribute("data-busy");
        if (!data || data.ok === false) {
          var fail = document.querySelector("[data-boot-banner]");
          if (fail) {
            fail.hidden = false;
            fail.textContent = (data && data.message) || "No se pudo completar.";
          }
          return;
        }
        var pill = document.querySelector("[data-status]");
        if (pill) pill.textContent = (data && data.status_label) || "iniciando";
        var banner = document.querySelector("[data-job-note]");
        if (banner) banner.hidden = true;
        var match = location.pathname.match(/\/instancias\/(\d+)/);
        if (match) pollLine(match[1]);
      })
      .catch(function () {
        form.removeAttribute("data-busy");
      });
  }, true);

  document.querySelectorAll("[data-live]").forEach(function (root) {
    var image = root.querySelector(".live-screen");
    var id = root.getAttribute("data-live");
    if (!image || !id) return;
    var previous = "";
    var timer = null;

    function csrf() {
      var meta = document.querySelector('meta[name="csrf-token"]');
      return meta ? meta.getAttribute("content") : "";
    }

    function stopScreen() {
      root._loop = false;
      if (timer) window.clearTimeout(timer);
      timer = null;
      if (image.getAttribute("data-stream") === "1") {
        image.removeAttribute("data-stream");
        if (previous) URL.revokeObjectURL(previous);
        previous = "";
        image.src = "/instancias/" + id + "/pantalla-guardada";
      }
      image.hidden = !image.getAttribute("src");
    }

    function hasPicture() {
      return !!(image.getAttribute("src") && image.naturalWidth);
    }

    image.addEventListener("load", function () {
      if (image.getAttribute("data-stream") === "1" && image.naturalWidth) image.hidden = false;
    });
    image.addEventListener("error", function () {
      if (image.getAttribute("data-stream") === "1") return;
      image.removeAttribute("src");
      if (root.getAttribute("data-running") !== "si") image.hidden = true;
    });
    if (image.complete && image.naturalWidth) image.hidden = false;

    function point(event) {
      var box = image.getBoundingClientRect();
      if (!box.width || !box.height || !image.naturalWidth) return null;
      return {
        x: Math.round((event.clientX - box.left) / box.width * image.naturalWidth),
        y: Math.round((event.clientY - box.top) / box.height * image.naturalHeight)
      };
    }

    function showBoot(state, uptime, hint) {
      var seconds = parseInt(uptime || "0", 10) || 0;
      var ready = state === "ready";
      if (ready && hasPicture()) {
        image.hidden = false;
        root.classList.remove("is-cold-boot");
        return;
      }
      image.hidden = true;
      var windowSec = 180;
      var stalled = seconds >= windowSec || state === "empty" || state === "timeout";
      var cold = !ready && seconds > 0 && seconds < windowSec && !stalled;
      root.classList.toggle("is-cold-boot", !ready);
      var bootLabel = root.querySelector("[data-boot-label]");
      var bootFill = root.querySelector("[data-boot-fill]");
      var bootPct = root.querySelector("[data-boot-pct]");
      var label;
      var pct = null;
      if (stalled) {
        label = hint || "Android no pinta pantalla. Pulsa Reconstruir ahora.";
      } else if (cold) {
        label = hint || "Android está arrancando…";
        pct = Math.min(95, 12 + Math.round(seconds * 83 / windowSec));
      } else {
        label = hint || "Iniciando…";
      }
      if (bootLabel) bootLabel.textContent = label;
      if (bootFill) bootFill.style.width = (pct == null ? 12 : pct) + "%";
      if (bootPct) bootPct.textContent = pct == null ? "" : pct + "%";
    }

    function paint() {
      if (root.getAttribute("data-running") !== "si") {
        stopScreen();
        return;
      }
      var ctrl = new AbortController();
      var killer = window.setTimeout(function () { ctrl.abort(); }, 12000);
      fetch("/instancias/" + id + "/pantalla", { cache: "no-store", signal: ctrl.signal })
        .then(function (response) {
          var state = response.headers.get("x-screen-state") || "";
          var uptime = response.headers.get("x-uptime-sec") || "0";
          var hint = response.headers.get("x-boot-hint") || "";
          if (!response.ok) return { blob: null, state: state, uptime: uptime, hint: hint };
          return response.blob().then(function (blob) {
            return { blob: blob, state: state, uptime: uptime, hint: hint };
          });
        })
        .then(function (payload) {
          if (!payload || root.getAttribute("data-running") !== "si") return;
          var blob = payload.blob;
          if (!blob || !blob.size) {
            showBoot(payload.state || "", payload.uptime, payload.hint);
            return;
          }
          root._bootMisses = 0;
          var next = URL.createObjectURL(blob);
          image.src = next;
          image.hidden = false;
          image.setAttribute("data-stream", "1");
          if (previous) URL.revokeObjectURL(previous);
          previous = next;
        })
        .catch(function () {
          if (root.getAttribute("data-running") === "si") showBoot("timeout");
        })
        .finally(function () {
          window.clearTimeout(killer);
          if (root._loop && root.getAttribute("data-running") === "si") {
            timer = window.setTimeout(paint, 800);
          } else {
            root._loop = false;
          }
        });
    }

    function startScreen() {
      if (root._loop || root.getAttribute("data-running") !== "si") return;
      root._loop = true;
      paint();
    }

    root._setScreen = function (running) {
      root.setAttribute("data-running", running ? "si" : "");
      if (running) startScreen();
      else stopScreen();
    };

    var down = null;
    image.addEventListener("pointerdown", function (event) {
      if (image.hidden) return;
      down = point(event);
      image.setPointerCapture(event.pointerId);
    });
    image.addEventListener("pointerup", function (event) {
      if (!down) return;
      var end = point(event) || down;
      var body = new URLSearchParams();
      body.set("csrf", csrf());
      var moved = Math.abs(end.x - down.x) + Math.abs(end.y - down.y) > 12;
      var url = "/instancias/" + id + (moved ? "/gesto" : "/toque");
      if (moved) {
        body.set("x1", String(down.x));
        body.set("y1", String(down.y));
        body.set("x2", String(end.x));
        body.set("y2", String(end.y));
      } else {
        body.set("x", String(end.x));
        body.set("y", String(end.y));
      }
      down = null;
      fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: body
      });
    });

    if (root.getAttribute("data-running") === "si") startScreen();
  });

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  function paintIdleClock() {
    var now = new Date();
    document.querySelectorAll("[data-idle-clock]").forEach(function (node) {
      node.textContent = now.toLocaleTimeString("es-CO", { hour: "2-digit", minute: "2-digit", hour12: false });
    });
    document.querySelectorAll("[data-idle-date]").forEach(function (node) {
      var text = now.toLocaleDateString("es-CO", { weekday: "long", day: "numeric", month: "long" });
      node.textContent = text.charAt(0).toUpperCase() + text.slice(1);
    });
  }
  paintIdleClock();
  window.setInterval(paintIdleClock, 30000);

  document.addEventListener("click", function (event) {
    var keyBtn = event.target.closest("[data-key]");
    var shotBtn = event.target.closest("[data-shot]");
    var fullBtn = event.target.closest("[data-full]");
    if (!keyBtn && !shotBtn && !fullBtn) return;
    var shell = (keyBtn || shotBtn || fullBtn).closest(".device-vmos") || document;
    var live = shell.querySelector("[data-live]");
    var id = live ? live.getAttribute("data-live") : "";
    if (!id) return;
    if (keyBtn) {
      var body = new URLSearchParams();
      body.set("csrf", csrfToken());
      body.set("code", keyBtn.getAttribute("data-key") || "");
      fetch("/instancias/" + id + "/tecla", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: body
      });
      return;
    }
    if (shotBtn) {
      var frame = shell.querySelector(".live-screen");
      var link = document.createElement("a");
      link.href = (frame && frame.src) || ("/instancias/" + id + "/pantalla-guardada");
      link.download = "pantalla-" + id + ".png";
      link.click();
      return;
    }
    if (fullBtn && live && live.requestFullscreen) {
      if (document.fullscreenElement) document.exitFullscreen();
      else live.requestFullscreen();
    }
  });

  document.querySelectorAll("[data-camera]").forEach(function (root) {
    var video = root.querySelector(".camera-view");
    var button = root.querySelector("[data-camera-start]");
    var note = root.querySelector("[data-camera-note]");
    var stream = null;
    var facing = "user";
    if (!button || !video) return;

    function stopStream() {
      if (!stream) return;
      stream.getTracks().forEach(function (track) { track.stop(); });
      stream = null;
    }

    function showNote(text) {
      if (note) note.textContent = text;
    }

    async function start() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        showNote("Este navegador no puede usar la cámara.");
        return;
      }
      if (!window.isSecureContext) {
        showNote("Desde el celular la cámara pide HTTPS. En este equipo, abre la página como localhost.");
        return;
      }
      stopStream();
      var attempts = [
        { audio: true, video: { facingMode: facing, width: { ideal: 1280 }, height: { ideal: 720 } } },
        { audio: false, video: { facingMode: facing } },
        { audio: false, video: true }
      ];
      var lastError = null;
      for (var i = 0; i < attempts.length; i += 1) {
        try {
          stream = await navigator.mediaDevices.getUserMedia(attempts[i]);
          lastError = null;
          break;
        } catch (error) {
          lastError = error;
        }
      }
      if (!stream) {
        showNote(lastError && lastError.name === "NotAllowedError"
          ? "Permiso de cámara o micrófono denegado. Actívalo en el navegador y vuelve a pulsar."
          : "No se pudo abrir la cámara de este equipo.");
        return;
      }
      video.srcObject = stream;
      video.hidden = false;
      video.muted = true;
      try { await video.play(); } catch (error) { /* el gesto ya abrió el permiso */ }
      var label = button.querySelector("span");
      if (label) label.textContent = facing === "user" ? "Frontal" : "Trasera";
      showNote("Cámara y micrófono de este equipo activos. Pulsa otra vez para cambiar de cámara.");
    }

    button.addEventListener("click", function () {
      if (stream) facing = facing === "user" ? "environment" : "user";
      start();
    });
    window.addEventListener("pagehide", stopStream);
  });

  var search = document.querySelector("[data-filter]");
  if (search) {
    var rows = Array.prototype.slice.call(document.querySelectorAll("[data-name]"));
    search.addEventListener("input", function () {
      var query = search.value.trim().toLowerCase();
      rows.forEach(function (row) {
        var name = (row.getAttribute("data-name") || "").toLowerCase();
        row.hidden = query.length > 0 && name.indexOf(query) === -1;
      });
    });
  }

  var poller = document.querySelector("[data-poll]");
  if (!poller) {
    return;
  }
  var url = poller.getAttribute("data-poll");

  function setText(selector, value) {
    document.querySelectorAll(selector).forEach(function (node) {
      node.textContent = value;
    });
  }

  var pollTimer = null;
  function schedule(ms) {
    if (pollTimer) window.clearTimeout(pollTimer);
    pollTimer = window.setTimeout(tick, ms);
  }

  function tick() {
    fetch(url, { headers: { Accept: "application/json" } })
      .then(function (response) {
        if (!response.ok) return null;
        return response.json();
      })
      .then(function (data) {
        if (!data) {
          schedule(15000);
          return;
        }
        if (data.cpu_percent != null) setText("[data-cpu]", data.cpu_percent + " %");
        if (data.memory_mb != null) setText("[data-ram]", data.memory_mb + " MB");
        if (data.status_label) setText("[data-status]", data.status_label);
        if (typeof data.boot_hint === "string") {
          var bootBanner = document.querySelector("[data-boot-banner]");
          if (bootBanner) {
            bootBanner.hidden = !data.boot_hint;
            if (data.boot_hint) bootBanner.textContent = data.boot_hint;
          }
        }
        if (typeof data.status === "string") {
          document.querySelectorAll("[data-live]").forEach(function (root) {
            if (typeof root._setScreen === "function") {
              root._setScreen(data.status === "running" || data.db_status === "iniciando");
            }
          });
        }
        if (Array.isArray(data.instances)) {
          data.instances.forEach(function (row) {
            setText('[data-cpu-for="' + row.id + '"]', row.cpu_percent + " %");
            setText('[data-ram-for="' + row.id + '"]', row.memory_mb + " MB");
          });
        }
        var logs = document.querySelector("[data-logs]");
        if (logs && typeof data.logs === "string") logs.textContent = data.logs || "Sin registros todavía.";
        if (data.ok === false && data.message) {
          var banners = Array.prototype.slice.call(document.querySelectorAll(".banner"));
          var alreadyShown = banners.some(function (node) {
            return node.textContent.indexOf(data.message) !== -1;
          });
          if (!alreadyShown) setText("[data-metrics-note]", data.message);
        }
        if (data.db_status && data.db_status !== "iniciando") {
          document.querySelectorAll("form[data-busy]").forEach(function (form) {
            form.removeAttribute("data-busy");
            form.querySelectorAll("button").forEach(function (button) { button.disabled = false; });
          });
          var jobNote = document.querySelector("[data-job-note]");
          if (jobNote && !data.job) jobNote.hidden = true;
        }
        schedule(data.job || data.db_status === "iniciando" ? 2000 : 15000);
      })
      .catch(function () {
        setText("[data-metrics-note]", "No se pudo actualizar la medición.");
        schedule(15000);
      });
  }

  tick();
})();

(function () {
  function field(name) {
    return document.querySelector('[name="' + name + '"]');
  }
  function hex(bytes) {
    var out = "";
    var buf = new Uint8Array(bytes);
    crypto.getRandomValues(buf);
    for (var i = 0; i < buf.length; i++) out += buf[i].toString(16).padStart(2, "0");
    return out;
  }
  function luhn(body) {
    var total = 0;
    for (var i = body.length - 1, alt = true; i >= 0; i--, alt = !alt) {
      var digit = parseInt(body.charAt(i), 10);
      if (alt) {
        digit *= 2;
        if (digit > 9) digit -= 9;
      }
      total += digit;
    }
    return String((10 - (total % 10)) % 10);
  }
  function fillUnique(force) {
    var serial = field("identity_serial");
    var mac = field("identity_wifi_mac");
    var androidId = field("identity_android_id");
    var imei = field("identity_imei");
    var alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
    if (serial && (force || !serial.value)) {
      var text = "";
      var raw = hex(8);
      for (var s = 0; s < 11; s++) text += alphabet[parseInt(raw.substr((s * 2) % 14, 2), 16) % alphabet.length];
      serial.value = text;
    }
    if (mac && (force || !mac.value)) {
      var parts = hex(6).match(/.{2}/g);
      var first = (parseInt(parts[0], 16) | 2) & 254;
      parts[0] = first.toString(16).padStart(2, "0");
      mac.value = parts.join(":").toUpperCase();
    }
    if (androidId && (force || !androidId.value)) androidId.value = hex(8);
    if (imei && (force || !imei.value)) {
      var body = String(1 + (crypto.getRandomValues(new Uint8Array(1))[0] % 9));
      body += hex(8).replace(/[a-f]/g, function (ch) { return String(parseInt(ch, 16) % 10); }).slice(0, 13);
      imei.value = body + luhn(body);
    }
  }
  var sel = document.getElementById("identity-preset");
  if (!sel) return;
  sel.addEventListener("change", function () {
    var option = sel.options[sel.selectedIndex];
    if (!option || !option.value) return;
    [
      ["identity_brand", "brand"],
      ["identity_manufacturer", "manufacturer"],
      ["identity_model", "model"],
      ["identity_product_name", "product"],
      ["identity_device", "device"]
    ].forEach(function (pair) {
      var input = field(pair[0]);
      if (input) input.value = option.getAttribute("data-" + pair[1]) || "";
    });
    fillUnique(false);
  });
  var button = document.getElementById("identity-generate");
  if (button) button.addEventListener("click", function () { fillUnique(true); });
})();

(function () {
  var input = document.querySelector("[data-profile-file]");
  if (!input) return;
  input.addEventListener("change", function () {
    var file = input.files && input.files[0];
    if (!file) return;
    file.text().then(function (text) {
      var data = JSON.parse(text);
      var identity = data.identity || {};
      var map = {
        image: data.image,
        memory_mb: data.memory_mb,
        cpu: data.cpu,
        width: data.width,
        height: data.height,
        dpi: data.dpi,
        fps: data.fps,
        description: data.description,
        identity_brand: identity.brand,
        identity_manufacturer: identity.manufacturer,
        identity_model: identity.model,
        identity_product_name: identity.product_name,
        identity_device: identity.device,
        identity_serial: identity.serial,
        identity_wifi_mac: identity.wifi_mac,
        identity_android_id: identity.android_id,
        identity_imei: identity.imei
      };
      Object.keys(map).forEach(function (name) {
        var field = document.querySelector('[name="' + name + '"]');
        if (field && map[name] != null) field.value = String(map[name]);
      });
      ["identity_sensor_accel", "identity_sensor_gyro", "identity_sensor_light"].forEach(function (name) {
        var box = document.querySelector('[name="' + name + '"]');
        var key = name.replace("identity_sensor_", "");
        if (box) box.checked = identity["sensor_" + key] !== false;
      });
      var memfd = document.querySelector('[name="use_memfd"]');
      if (memfd) memfd.checked = data.use_memfd !== false;
    }).catch(function () {
      window.alert("Ese archivo no es un perfil JSON.");
    });
  });
})();
