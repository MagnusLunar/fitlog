// 热量账本 日期月历：替换浏览器自带的日期框。
//
// 页面里的 <input type="date"> 会被自动接管：输入框显示 YYYY-MM-DD，点击后弹出月历；
// 提交的值不变（仍是 YYYY-MM-DD），选好后触发 change 事件，所以表单和 data-goto 跳转都照常工作。
// 有记录的日子带标记（数据来自 /api/calendar?month=YYYY-MM）：
//   实心点 = 饮食记录完整，空心点 = 记了但不全，短横 = 有运动。
// 支持 min / max 属性（范围外的日期不可选）。键盘：方向键移动，PageUp / PageDown 翻月，Enter 选中，Esc 关闭。
// 这个脚本没有加载时，输入框就是浏览器自带的日期框，功能不受影响。
(function () {
  "use strict";

  var WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];
  var CN_WEEKDAYS = "日一二三四五六";
  var marksCache = {};      // "YYYY-MM" → { "YYYY-MM-DD": {food, exercise} }
  var pop = null;           // 弹层（整页共用一个）
  var owner = null;         // 当前打开弹层的输入框
  var shown = null;         // 弹层显示的月份：{ y, m }（m 从 0 开始）
  var focusDay = null;      // 键盘焦点所在的日期 "YYYY-MM-DD"

  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function iso(y, m, d) { return y + "-" + pad(m + 1) + "-" + pad(d); }
  function parse(value) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
    return m ? { y: Number(m[1]), m: Number(m[2]) - 1, d: Number(m[3]) } : null;
  }
  function todayIso() {
    // 以服务端的"今天"为准（服务器时区可能和浏览器不同）；还没拿到时用 body[data-today] 或浏览器的
    if (todayIso.server) return todayIso.server;
    var bodyToday = document.body && document.body.getAttribute("data-today");
    if (bodyToday && parse(bodyToday)) return bodyToday;
    // 兜底：浏览器当前时间减去「一天从几点开始」（body[data-day-start]），和服务端的「今天」一致
    var hours = Number(document.body && document.body.getAttribute("data-day-start")) || 0;
    var now = new Date(Date.now() - hours * 3600 * 1000);
    return iso(now.getFullYear(), now.getMonth(), now.getDate());
  }
  function shift(value, days) {
    var p = parse(value);
    var date = new Date(p.y, p.m, p.d + days);
    return iso(date.getFullYear(), date.getMonth(), date.getDate());
  }

  function formatShort(value, showToday) {
    var p = parse(value);
    if (!p) return "选择日期";
    var dt = new Date(p.y, p.m, p.d);
    var label = (p.m + 1) + "/" + p.d + " 周" + CN_WEEKDAYS[dt.getDay()];
    if (showToday && value === todayIso()) label += " · 今天";
    return label;
  }

  function syncShortLabel(input) {
    if (!input || !input.hasAttribute || !input.hasAttribute("data-short-date")) return;
    var wrap = input.closest && input.closest(".date-short-wrap");
    var txt = wrap && wrap.querySelector(".date-short-text");
    if (txt) txt.textContent = formatShort(input.value, input.getAttribute("data-short-date") === "today");
  }

  function ensureShortWrap(input) {
    if (!input.hasAttribute("data-short-date")) return;
    var wrap = input.closest && input.closest(".date-short-wrap");
    if (!wrap) {
      wrap = document.createElement("span");
      wrap.className = "date-short-wrap";
      input.parentNode.insertBefore(wrap, input);
      var btn = document.createElement("span");
      btn.className = "date-short-btn";
      btn.setAttribute("aria-hidden", "true");
      btn.innerHTML = '<svg class="date-short-ic" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 6h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1zM4 10h16M8 3v4M16 3v4"></path></svg><span class="date-short-text"></span>';
      wrap.appendChild(btn);
      wrap.appendChild(input);
    }
    syncShortLabel(input);
  }

  function upgrade(root) {
    (root || document).querySelectorAll('input[type="date"], input.date-input[data-short-date]').forEach(function (input) {
      if (input.type === "date") {
        input.type = "text";
        input.readOnly = true;
        input.classList.add("date-input");
        input.setAttribute("role", "combobox");
        input.setAttribute("aria-haspopup", "dialog");
        input.setAttribute("aria-expanded", "false");
        input.setAttribute("autocomplete", "off");
        if (!input.getAttribute("placeholder")) input.setAttribute("placeholder", "选择日期");
      }
      ensureShortWrap(input);
    });
  }

  function ensurePop() {
    if (pop) return pop;
    pop = document.createElement("div");
    pop.className = "date-pop";
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", "选择日期");
    pop.hidden = true;
    document.body.appendChild(pop);
    pop.addEventListener("click", onPopClick);
    pop.addEventListener("keydown", onPopKey);
    return pop;
  }

  function loadMarks(key) {
    if (marksCache[key]) return;
    marksCache[key] = {};
    fetch("/api/calendar?month=" + key, { headers: { "Accept": "application/json" }, credentials: "same-origin" })
      .then(function (resp) { return resp.ok ? resp.json() : null; })
      .then(function (data) {
        if (!data || !data.days) return;
        marksCache[key] = data.days;
        todayIso.server = data.today;
        // 标记到了就重画；键盘焦点原来在弹层里的话要放回去，否则方向键就失效了
        if (owner && shown && iso(shown.y, shown.m, 1).slice(0, 7) === key) render(pop.contains(document.activeElement));
      })
      .catch(function () { delete marksCache[key]; });   // 标记取不到不影响选日期
  }

  function render(moveFocus) {
    var key = iso(shown.y, shown.m, 1).slice(0, 7);
    loadMarks(key);
    var marks = marksCache[key] || {};
    var max = owner.getAttribute("max") || "";
    var min = owner.getAttribute("min") || "";
    var today = todayIso();
    var value = owner.value;
    var first = new Date(shown.y, shown.m, 1);
    var lead = (first.getDay() + 6) % 7;                 // 周一开头
    var count = new Date(shown.y, shown.m + 1, 0).getDate();
    var nextFirst = iso(shown.m === 11 ? shown.y + 1 : shown.y, (shown.m + 1) % 12, 1);
    var thisFirst = iso(shown.y, shown.m, 1);

    var html = '<div class="date-pop-head">' +
      '<button type="button" class="date-pop-nav" data-step="-1" aria-label="上个月"' +
      (min && thisFirst <= min ? " disabled" : "") + '>‹</button>' +
      '<strong>' + shown.y + " 年 " + (shown.m + 1) + " 月</strong>" +
      '<button type="button" class="date-pop-nav" data-step="1" aria-label="下个月"' +
      (max && nextFirst > max ? " disabled" : "") + ">›</button></div>" +
      '<div class="date-pop-grid">';
    WEEKDAYS.forEach(function (w) { html += '<span class="date-pop-weekday">' + w + "</span>"; });
    for (var i = 0; i < lead; i++) html += "<span></span>";
    for (var d = 1; d <= count; d++) {
      var day = iso(shown.y, shown.m, d);
      var mark = marks[day] || {};
      var classes = "date-pop-day" + (day === value ? " selected" : "") + (day === today ? " today" : "");
      var notes = [];
      if (mark.food === "complete") notes.push("饮食记录完整");
      if (mark.food === "partial") notes.push("饮食记得不全");
      if (mark.exercise) notes.push("有运动");
      html += '<button type="button" class="' + classes + '" data-day="' + day + '"' +
        ((max && day > max) || (min && day < min) ? " disabled" : "") +
        ' tabindex="' + (day === focusDay ? "0" : "-1") + '"' +
        ' aria-label="' + (shown.m + 1) + " 月 " + d + " 日" + (notes.length ? "，" + notes.join("，") : "") + '"' +
        (day === value ? ' aria-pressed="true"' : "") + ">" +
        "<span>" + d + "</span>" +
        '<span class="date-pop-marks">' +
        (mark.food ? '<i class="mark-food ' + mark.food + '"></i>' : "") +
        (mark.exercise ? '<i class="mark-exercise"></i>' : "") +
        "</span></button>";
    }
    html += "</div>" +
      '<div class="date-pop-foot">' +
      '<span class="date-pop-legend">' +
      '<i class="mark-food complete"></i>记录完整' +
      '<i class="mark-food partial"></i>记得不全' +
      '<i class="mark-exercise"></i>有运动</span>' +
      '<button type="button" class="date-pop-today" data-day="' + today + '"' +
      ((max && today > max) || (min && today < min) ? " disabled" : "") + ">今天</button></div>";
    pop.innerHTML = html;
    if (moveFocus) {
      var target = pop.querySelector('[data-day="' + focusDay + '"]:not(:disabled)') ||
        pop.querySelector(".date-pop-day:not(:disabled)");
      if (target) target.focus();
    }
  }

  function place() {
    var rect = owner.getBoundingClientRect();
    var width = pop.offsetWidth;
    var fixed = pop.style.position === "fixed";
    var sx = fixed ? 0 : window.scrollX;
    var sy = fixed ? 0 : window.scrollY;
    var left = Math.min(rect.left + sx, sx + document.documentElement.clientWidth - width - 8);
    var top = rect.bottom + sy + 6;
    // 下方放不下时放到输入框上方
    if (rect.bottom + pop.offsetHeight + 12 > window.innerHeight && rect.top > pop.offsetHeight + 12) {
      top = rect.top + sy - pop.offsetHeight - 6;
    }
    pop.style.left = Math.max(8, left) + "px";
    pop.style.top = top + "px";
  }

  function open(input) {
    ensurePop();
    var dlg = input.closest ? input.closest("dialog[open]") : null;
    if (dlg) {
      if (pop.parentNode !== dlg) dlg.appendChild(pop);
      pop.style.position = "fixed";
    } else {
      if (pop.parentNode !== document.body) document.body.appendChild(pop);
      pop.style.position = "";
    }
    owner = input;
    var start = parse(input.value) || parse(todayIso());
    var max = input.getAttribute("max") || "";
    var min = input.getAttribute("min") || "";
    focusDay = iso(start.y, start.m, start.d);
    if (max && focusDay > max) { focusDay = max; start = parse(max); }
    if (min && focusDay < min) { focusDay = min; start = parse(min); }
    shown = { y: start.y, m: start.m };
    pop.hidden = false;
    input.setAttribute("aria-expanded", "true");
    render(true);
    place();
  }

  function close(refocus) {
    if (!owner) return;
    var input = owner;
    owner = null;
    pop.hidden = true;
    input.setAttribute("aria-expanded", "false");
    if (refocus) input.focus();
  }

  function pick(day) {
    var input = owner;
    close(true);
    if (input.value === day) return;
    input.value = day;
    syncShortLabel(input);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function step(months) {
    var date = new Date(shown.y, shown.m + months, 1);
    shown = { y: date.getFullYear(), m: date.getMonth() };
    var p = parse(focusDay);
    var last = new Date(shown.y, shown.m + 1, 0).getDate();
    focusDay = iso(shown.y, shown.m, Math.min(p.d, last));
    var max = owner.getAttribute("max") || "";
    var min = owner.getAttribute("min") || "";
    if (max && focusDay > max) focusDay = max;
    if (min && focusDay < min) focusDay = min;
    render(true);
  }

  function onPopClick(evt) {
    var nav = evt.target.closest(".date-pop-nav");
    if (nav && !nav.disabled) {
      evt.stopPropagation();
      step(Number(nav.getAttribute("data-step")));
      return;
    }
    var day = evt.target.closest("[data-day]");
    if (day && !day.disabled) pick(day.getAttribute("data-day"));
  }

  var KEY_STEPS = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };

  function onPopKey(evt) {
    if (evt.key === "Escape") { evt.preventDefault(); evt.stopPropagation(); close(true); return; }
    if (evt.key === "PageUp" || evt.key === "PageDown") { evt.preventDefault(); step(evt.key === "PageUp" ? -1 : 1); return; }
    if (!(evt.key in KEY_STEPS) || !evt.target.classList.contains("date-pop-day")) return;
    evt.preventDefault();
    var next = shift(evt.target.getAttribute("data-day"), KEY_STEPS[evt.key]);
    var max = owner.getAttribute("max") || "";
    var min = owner.getAttribute("min") || "";
    if ((max && next > max) || (min && next < min)) return;
    focusDay = next;
    var p = parse(next);
    if (p.y !== shown.y || p.m !== shown.m) shown = { y: p.y, m: p.m };
    render(true);
  }

  // 月历开着时点外面：只关闭月历，这一下点击在捕获阶段吃掉，不会落到后面的链接 / 按钮上（任务 061）。
  // 点的是打开它的那个输入框时不拦，交给下面的处理器收起。
  document.addEventListener("click", function (evt) {
    if (!owner || pop.contains(evt.target) || evt.target === owner) return;
    close(false);
    evt.preventDefault();
    evt.stopPropagation();
  }, true);

  document.addEventListener("click", function (evt) {
    var input = evt.target.closest ? evt.target.closest("input.date-input") : null;
    if (input) {
      if (owner === input) close(false); else { close(false); open(input); }
    }
  });

  document.addEventListener("keydown", function (evt) {
    var el = evt.target;
    if (!el.classList || !el.classList.contains("date-input")) return;
    if (evt.key === "Enter" || evt.key === " " || evt.key === "ArrowDown") {
      evt.preventDefault();
      if (owner !== el) open(el);
    } else if (evt.key === "Escape" && owner === el) {
      close(false);
    }
  });

  document.addEventListener("change", function (evt) {
    var el = evt.target;
    if (el && el.hasAttribute && el.hasAttribute("data-short-date")) syncShortLabel(el);
  });

  window.addEventListener("resize", function () { if (owner) place(); });

  // HTMX 局部刷新或整页表单替换 <main>：新出现的日期框要重新接管；记录可能变了，标记缓存作废
  function onDomUpdated() {
    marksCache = {};
    if (owner && !document.body.contains(owner)) { owner = null; pop.hidden = true; }
    upgrade(document);
  }
  document.addEventListener("htmx:afterSettle", onDomUpdated);
  document.addEventListener("fitlog:main-swapped", onDomUpdated);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { upgrade(document); });
  } else {
    upgrade(document);
  }
})();
