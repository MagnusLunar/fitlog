// 新建 / 编辑计划表单交互：类型切换、星期全选联动、时间点增删、饮水按时间段生成。
(function () {
  "use strict";

  function getForm() {
    return document.getElementById("plan-form");
  }

  function syncKindPanels() {
    var form = getForm();
    if (!form) return;
    var checked = form.querySelector("input[data-plan-kind]:checked");
    var kind = checked ? checked.value : "count";
    form.querySelectorAll("[data-kind-panel]").forEach(function (panel) {
      panel.hidden = panel.getAttribute("data-kind-panel") !== kind;
    });
    syncDailyCount();
  }

  function syncDailyCount() {
    var form = getForm();
    if (!form) return;
    var wrap = form.querySelector("[data-daily-count-wrap]");
    var list = document.getElementById("count-time-list");
    if (!wrap || !list) return;
    var hasTime = Array.prototype.some.call(list.querySelectorAll("input[type='time']"), function (inp) {
      return Boolean((inp.value || "").trim());
    });
    wrap.classList.toggle("is-dimmed", hasTime);
    var input = wrap.querySelector("input[name='daily_count']");
    if (input) input.disabled = hasTime;
  }

  function createTimeRow(name, value) {
    var row = document.createElement("div");
    row.className = "time-row";
    var inp = document.createElement("input");
    inp.type = "time";
    inp.name = name;
    inp.value = value || "";
    inp.setAttribute("aria-label", name === "water_times" ? "饮水检查时间" : "打卡时间");
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "secondary outline small-button";
    btn.setAttribute("data-remove-time", "");
    btn.textContent = "删除";
    row.appendChild(inp);
    row.appendChild(btn);
    return row;
  }

  function parseMin(hhmm) {
    var parts = (hhmm || "").split(":");
    if (parts.length !== 2) return null;
    var h = parseInt(parts[0], 10);
    var m = parseInt(parts[1], 10);
    if (isNaN(h) || isNaN(m) || h < 0 || h > 23 || m < 0 || m > 59) return null;
    return h * 60 + m;
  }

  function fmtMin(total) {
    var h = Math.floor(total / 60);
    var m = total % 60;
    return (h < 10 ? "0" : "") + h + ":" + (m < 10 ? "0" : "") + m;
  }

  function generateWaterTimes() {
    var form = getForm();
    if (!form) return;
    var startEl = form.querySelector("[data-gen-start]");
    var endEl = form.querySelector("[data-gen-end]");
    var countEl = form.querySelector("[data-gen-count]");
    var list = document.getElementById("water-time-list");
    if (!startEl || !endEl || !countEl || !list) return;

    var s = parseMin(startEl.value);
    var e = parseMin(endEl.value);
    var n = parseInt(countEl.value, 10);
    if (s === null || e === null || isNaN(n) || n < 1 || n > 24) return;
    if (n > 1 && e <= s) return;

    var slots = [];
    if (n === 1) {
      slots.push(fmtMin(s));
    } else {
      for (var i = 0; i < n; i++) {
        var mins = Math.round(s + ((e - s) * i) / (n - 1));
        var str = fmtMin(mins);
        if (slots.indexOf(str) < 0) slots.push(str);
      }
    }
    list.innerHTML = "";
    slots.forEach(function (t) {
      list.appendChild(createTimeRow("water_times", t));
    });
  }

  document.addEventListener("change", function (evt) {
    var form = getForm();
    var t = evt.target;
    if (!form || !t || !form.contains(t)) return;
    if (t.matches("input[data-plan-kind]")) {
      syncKindPanels();
      return;
    }
    if (t.matches("input[data-wd-all]")) {
      form.querySelectorAll("input[data-wd-day]").forEach(function (box) {
        box.checked = t.checked;
      });
      return;
    }
    if (t.matches("input[data-wd-day]")) {
      var days = form.querySelectorAll("input[data-wd-day]");
      var allChecked = Array.prototype.every.call(days, function (b) { return b.checked; });
      var allBox = form.querySelector("input[data-wd-all]");
      if (allBox) allBox.checked = allChecked;
      return;
    }
    if (t.matches("#count-time-list input[type='time']")) {
      syncDailyCount();
    }
  });

  document.addEventListener("click", function (evt) {
    var form = getForm();
    if (!form || !evt.target || !form.contains(evt.target)) return;
    var addBtn = evt.target.closest && evt.target.closest("[data-add-time]");
    if (addBtn) {
      var listId = addBtn.getAttribute("data-add-time");
      var name = addBtn.getAttribute("data-time-name") || "times";
      var list = document.getElementById(listId);
      if (list) {
        var row = createTimeRow(name, "");
        list.appendChild(row);
        var inp = row.querySelector("input[type='time']");
        if (inp) inp.focus();
        syncDailyCount();
      }
      return;
    }
    var rmBtn = evt.target.closest && evt.target.closest("[data-remove-time]");
    if (rmBtn) {
      var rowEl = rmBtn.closest(".time-row");
      if (rowEl) rowEl.remove();
      syncDailyCount();
      return;
    }
    if (evt.target.closest && evt.target.closest("[data-gen-water-times]")) {
      generateWaterTimes();
    }
  });

  // 任务 059 B4：新建打卡计划时按名称预选「自动完成」（用户自己选过就不再动）
  function linkDefaultForName(name) {
    name = name || "";
    if (/体重|称重/.test(name)) return "weight";
    if (/运动|训练|健身|跑步/.test(name)) return "exercise";
    return "";
  }
  document.addEventListener("input", function (evt) {
    var form = getForm();
    if (!form || !evt.target || evt.target.name !== "name" || !form.contains(evt.target)) return;
    var sel = form.querySelector("select[data-plan-link]");
    if (!sel || sel.hasAttribute("data-link-touched")) return;
    sel.value = linkDefaultForName(evt.target.value);
  });
  document.addEventListener("change", function (evt) {
    var sel = evt.target && evt.target.matches && evt.target.matches("select[data-plan-link]") ? evt.target : null;
    if (sel) sel.setAttribute("data-link-touched", "1");
  });

  document.addEventListener("fitlog:main-swapped", syncKindPanels);
  syncKindPanels();
})();
