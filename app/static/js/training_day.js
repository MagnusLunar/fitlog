// 训练日编辑：上移 / 下移 / 移除动作；计划组的加一组 / 删一组 / 按上次填入；选了动作后清空搜索。
// 顺序就是提交的 movement 字段的顺序。
(function () {
  "use strict";

  // 组号和"上次"列按行的位置重排（"上次"的各组存在表格的 data-prev 里）
  function renumber(tbody) {
    var prev = [];
    try { prev = JSON.parse(tbody.closest("table").getAttribute("data-prev") || "[]"); } catch (e) { prev = []; }
    tbody.querySelectorAll("tr.set-row").forEach(function (tr, i) {
      var no = tr.querySelector(".set-no");
      if (no) no.textContent = i + 1;
      var p = tr.querySelector(".set-prev");
      if (p) p.textContent = prev[i] || "—";
    });
  }

  // 组的类型改成热身：整行换个颜色
  document.addEventListener("change", function (evt) {
    var t = evt.target;
    if (t.tagName === "SELECT" && /_kind$/.test(t.name || "") && t.closest("tr.set-row")) {
      t.closest("tr.set-row").classList.toggle("warmup", t.value === "warmup");
    }
  });

  document.addEventListener("click", function (evt) {
    var t = evt.target;
    if (!t.closest) return;
    var move = t.closest("[data-move]");
    if (move) {
      var li = move.closest("li");
      if (move.getAttribute("data-move") === "-1" && li.previousElementSibling) li.parentNode.insertBefore(li, li.previousElementSibling);
      if (move.getAttribute("data-move") === "1" && li.nextElementSibling) li.parentNode.insertBefore(li.nextElementSibling, li);
      move.focus();
      return;
    }
    var add = t.closest("[data-add-set]");
    if (add) {
      var tbody = add.closest(".day-item").querySelector("tbody");
      var rows = tbody.querySelectorAll("tr.set-row");
      if (!rows.length) return;
      var lastRow = rows[rows.length - 1];
      var copy = lastRow.cloneNode(true);
      var selects = lastRow.querySelectorAll("select");
      if (selects.length) {
        selects.forEach(function (sel, i) { copy.querySelectorAll("select")[i].value = sel.value; });
      } else {
        copy.classList.remove("warmup");
        copy.querySelectorAll("input[type=hidden]").forEach(function (input) {
          if (/_rpe$/.test(input.name || "")) input.value = "";
          else if (/_kind$/.test(input.name || "")) input.value = "work";
        });
      }
      tbody.appendChild(copy);
      renumber(tbody);
      return;
    }
    var removeSet = t.closest("[data-remove-set]");
    if (removeSet) {
      var row = removeSet.closest("tr");
      var body = row.parentNode;
      if (body.querySelectorAll("tr.set-row").length > 1) row.remove();
      else {
        row.classList.remove("warmup");
        row.querySelectorAll("input").forEach(function (input) {
          input.value = /_kind$/.test(input.name || "") ? "work" : "";
        });
        row.querySelectorAll("select").forEach(function (sel) { sel.value = "work"; });
      }
      renumber(body);
      return;
    }
    var fill = t.closest("[data-fill-last]");
    if (fill) {
      var item = fill.closest(".day-item");
      var tpl = item.querySelector("template[data-last-rows]");
      var target = item.querySelector("tbody");
      if (tpl && target) {
        target.innerHTML = "";
        target.appendChild(tpl.content.cloneNode(true));
        renumber(target);
      }
      return;
    }
    var remove = t.closest("[data-remove-item]");
    if (remove) { remove.closest("li").remove(); }
  });

  document.addEventListener("htmx:afterSwap", function (evt) {
    if (!evt.detail.target || evt.detail.target.id !== "day-items") return;
    // 同一个动作只保留一次
    var seen = {};
    evt.detail.target.querySelectorAll("li[data-movement]").forEach(function (li) {
      var id = li.getAttribute("data-movement");
      if (seen[id]) li.remove(); else seen[id] = true;
    });
    var search = document.getElementById("movement-search");
    if (search) search.value = "";
    var results = document.getElementById("pick-results");
    if (results) results.innerHTML = "";
  });

  // 搜索框里回车：选第一个结果，不提交表单
  document.addEventListener("keydown", function (evt) {
    if (evt.key !== "Enter" || !evt.target || evt.target.id !== "movement-search") return;
    evt.preventDefault();
    var first = document.querySelector("#pick-results .pick");
    if (first) first.click();
  });
})();
