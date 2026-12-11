/* Канбан (spec.md FR-36..FR-38, §11.3): перетаскивание карточек и переходы.
   Drag включается флагом data-can-drag="1" на контейнере (руководителю —
   просмотр). Ошибка 409 возвращает карточку на исходное место и показывает
   красный баннер с таблицей дефицита; автоскрытие 10 с. */
(function () {
  "use strict";

  var board = document.getElementById("kanban-board");
  if (!board) return;
  var canDrag = board.getAttribute("data-can-drag") === "1";
  var saved = null;
  var bannerTimer = null;

  function ensureBannerHost() {
    var host = document.getElementById("kanban-banner");
    if (!host) {
      host = document.createElement("div");
      host.id = "kanban-banner";
      host.className = "kanban-banner alert alert-danger alert-dismissible";
      host.setAttribute("role", "alert");
      var content = document.querySelector(".content") || document.body;
      content.appendChild(host);
    }
    return host;
  }

  function hideBanner() {
    var host = document.getElementById("kanban-banner");
    if (host) host.remove();
    if (bannerTimer) { clearTimeout(bannerTimer); bannerTimer = null; }
  }

  function esc(s) {
    var div = document.createElement("div");
    div.textContent = s == null ? "" : String(s);
    return div.innerHTML;
  }

  function showBanner(message, details) {
    var host = ensureBannerHost();
    var html = '<button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Закрыть"></button>';
    html += '<div><strong>Не удалось выполнить переход.</strong> ' + esc(message) + "</div>";
    if (details && details.length) {
      html += '<table class="table table-sm table-bordered mt-2 mb-0 bg-white">' +
        "<thead><tr><th>Номенклатура</th><th>Склад</th><th>Остаток</th><th>Требуется</th><th>Ед.</th></tr></thead><tbody>";
      details.forEach(function (d) {
        html += "<tr><td>" + esc(d.nomenclature) + "</td><td>" + esc(d.warehouse) + "</td><td>" +
          esc(d.available) + "</td><td>" + esc(d.required) + "</td><td>" + esc(d.unit) + "</td></tr>";
      });
      html += "</tbody></table>";
    }
    host.innerHTML = html;
    host.style.display = "block";
    if (bannerTimer) clearTimeout(bannerTimer);
    bannerTimer = setTimeout(hideBanner, 10000); // автоскрытие 10 с
  }

  function transition(taskId, to) {
    return fetch("/api/v1/tasks/" + taskId + "/transition", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ to: to }),
    }).then(function (resp) {
      if (resp.ok) {
        window.location.reload();
        return null;
      }
      return resp
        .json()
        .catch(function () { return null; })
        .then(function (data) {
          var err = (data && data.error) || {};
          showBanner(err.message || "Операция недоступна.", err.details || []);
          throw new Error("transition failed");
        });
    }, function () {
      // сетевая ошибка (обрыв/таймаут): карточка возвращается, баннер показывается
      showBanner("Сервер недоступен. Повторите попытку.", []);
      throw new Error("network error");
    });
  }

  // Кнопки переходов на карточке (доступность с клавиатуры).
  board.addEventListener("click", function (e) {
    var btn = e.target.closest(".btn-transition");
    if (!btn) return;
    e.preventDefault();
    var card = btn.closest(".kanban-card");
    if (!card) return;
    btn.disabled = true;
    transition(card.getAttribute("data-task-id"), btn.getAttribute("data-to")).catch(
      function () { btn.disabled = false; }
    );
  });

  if (!canDrag || typeof Sortable === "undefined") return;

  Array.prototype.forEach.call(
    board.querySelectorAll(".kanban-col-body"),
    function (el) {
      /* global Sortable */
      new Sortable(el, {
        group: "kanban",
        animation: 150,
        onStart: function (evt) {
          // запоминаем исходное место, чтобы вернуть карточку при ошибке
          saved = { parent: evt.item.parentNode, next: evt.item.nextElementSibling };
        },
        onEnd: function (evt) {
          var card = evt.item;
          var taskId = card.getAttribute("data-task-id");
          var toCol = evt.to.getAttribute("data-status");
          var fromCol = evt.from.getAttribute("data-status");
          // известные колонки — иначе (дроп мимо колонок) не отправляем переход
          var known = ["NEW", "READY", "IN_WORK", "RELEASED", "SHIPPED"];
          if (!taskId || !toCol || toCol === fromCol || known.indexOf(toCol) === -1) {
            if (saved && saved.parent) {
              var card = evt.item;
              saved.parent.insertBefore(card, saved.next);
            }
            return;
          }
          transition(taskId, toCol).catch(function () {
            // карточка возвращается в исходную колонку (FR-37)
            if (saved && saved.parent) {
              saved.parent.insertBefore(card, saved.next);
            }
          });
        },
      });
    }
  );
})();
