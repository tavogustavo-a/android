(function () {
  var params = new URLSearchParams(window.location.search);
  var id = params.get("id");
  var screen = document.getElementById("screen");
  var offline = document.getElementById("offline");
  if (!id) return;

  function post(url, fields) {
    var body = new URLSearchParams();
    Object.keys(fields || {}).forEach(function (key) { body.set(key, String(fields[key])); });
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: body
    }).then(function (response) { return response.json(); });
  }

  function paint(item) {
    document.title = item ? item.name : "Android";
    document.getElementById("offline-title").textContent = item ? item.name : "Android";
    if (!item || !item.running) {
      screen.hidden = true;
      screen.removeAttribute("src");
      offline.hidden = false;
      document.getElementById("offline-text").textContent = (item && item.error) || "Pulsa Iniciar en la lista para encender este Android.";
      return;
    }
    offline.hidden = true;
    if (screen.getAttribute("data-id") !== String(item.id)) {
      screen.setAttribute("data-id", String(item.id));
      screen.src = "/escritorio/instancias/" + item.id + "/flujo";
    }
    screen.hidden = false;
  }

  function load() {
    fetch("/api/escritorio/estado", { cache: "no-store" })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        var item = (data.instances || []).find(function (row) { return String(row.id) === String(id); });
        paint(item);
      });
  }

  function point(event) {
    var box = screen.getBoundingClientRect();
    if (!box.width || !box.height || !screen.naturalWidth) return null;
    return {
      x: Math.round((event.clientX - box.left) / box.width * screen.naturalWidth),
      y: Math.round((event.clientY - box.top) / box.height * screen.naturalHeight)
    };
  }

  var down = null;
  screen.addEventListener("pointerdown", function (event) {
    down = point(event);
    try { screen.setPointerCapture(event.pointerId); } catch (error) { /* el arrastre sigue */ }
  });
  screen.addEventListener("pointerup", function (event) {
    if (!down) return;
    var end = point(event) || down;
    var moved = Math.abs(end.x - down.x) + Math.abs(end.y - down.y) > 12;
    var fields = moved
      ? { x1: down.x, y1: down.y, x2: end.x, y2: end.y }
      : { x: end.x, y: end.y };
    down = null;
    post("/escritorio/instancias/" + id + (moved ? "/gesto" : "/toque"), fields);
  });
  document.querySelectorAll("[data-key]").forEach(function (button) {
    button.addEventListener("click", function () {
      post("/api/escritorio/instancias/" + id + "/tecla", { code: button.getAttribute("data-key") });
    });
  });

  load();
  window.setInterval(load, 3000);
})();
