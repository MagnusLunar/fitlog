// 记录训练页：加组 / 删组 / 移除动作 / 加动作后重新估算。数字都由服务端计算（/exercise/workout/preview）。
(function () {
  "use strict";

  function form() { return document.getElementById("workout-form"); }
  function recalc() { if (window.htmx && form()) window.htmx.trigger(form(), "recalc"); }

  var WEEKDAYS = "日一二三四五六";
  function formatDatePill(val) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec((val || "").trim());
    if (!m) return val || "";
    var dt = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    return Number(m[2]) + "/" + Number(m[3]) + " 周" + WEEKDAYS[dt.getDay()];
  }

  function syncMobileMeta() {
    var f = form();
    if (!f) return;
    var dateInput = f.querySelector("input[name=date]");
    var dateText = f.querySelector("[data-mx-date-text]");
    if (dateInput && dateText) dateText.textContent = formatDatePill(dateInput.value);
    var durInput = f.querySelector("input[name=duration]");
    var durWrap = durInput && durInput.closest(".mx-pill-dur");
    if (durInput && durWrap) durWrap.classList.toggle("is-empty", !durInput.value.trim());
    var search = document.getElementById("movement-search");
    var searchBox = search && search.closest(".mx-search-box");
    if (search && searchBox) searchBox.classList.toggle("has-value", Boolean(search.value.trim()));
  }

  // 组号和"上次"列按行的位置重排（"上次"的各组存在表格的 data-prev 里）
  function renumber(tbody) {
    var prev = [];
    try { prev = JSON.parse(tbody.closest("table").getAttribute("data-prev") || "[]"); } catch (e) { prev = []; }
    tbody.querySelectorAll("tr.set-row").forEach(function (tr, i) {
      var cell = tr.querySelector(".set-no");
      if (cell) cell.textContent = String(i + 1);
      var p = tr.querySelector(".set-prev");
      if (p) p.textContent = prev[i] || "—";
    });
  }

  // 组的类型改成热身：整行换个颜色；同步手机端胶囊显示
  document.addEventListener("change", function (evt) {
    var t = evt.target;
    if (t.tagName === "SELECT" && /_kind$/.test(t.name || "") && t.closest("tr.set-row")) {
      t.closest("tr.set-row").classList.toggle("warmup", t.value === "warmup");
    }
    if (t && (t.name === "date" || t.name === "duration")) syncMobileMeta();
  });

  document.addEventListener("input", function (evt) {
    var t = evt.target;
    if (t && (t.name === "duration" || t.id === "movement-search")) syncMobileMeta();
  });

  document.addEventListener("click", function (evt) {
    var t = evt.target;
    if (!t.closest) return;
    var add = t.closest("[data-add-set]");
    if (add) {
      var tbody = add.closest(".workout-entry").querySelector("tbody");
      var rows = tbody.querySelectorAll("tr.set-row");
      if (!rows.length) return;
      var last = rows[rows.length - 1];
      var copy = last.cloneNode(true);
      // 复制上一组；select 的选中状态不会随 cloneNode 复制，手动带上。
      // 列隐藏时（没有 kind 下拉框），新加的组固定为「正式」、RPE 为空。
      var selects = last.querySelectorAll("select");
      if (selects.length) {
        selects.forEach(function (sel, i) { copy.querySelectorAll("select")[i].value = sel.value; });
      } else {
        copy.classList.remove("warmup");
        copy.querySelectorAll("input[type=hidden]").forEach(function (input) {
          if (/_rpe$/.test(input.name || "")) input.value = "";
          else if (/_kind$/.test(input.name || "")) input.value = "work";
        });
      }
      if (copy.hasAttribute("data-tick-row")) prepareTickCopy(last, copy);
      tbody.appendChild(copy);
      renumber(tbody);
      recalc();
      afterTickChange();
      return;
    }
    var removeSet = t.closest("[data-remove-set]");
    if (removeSet) {
      var row = removeSet.closest("tr");
      var body = row.parentNode;
      if (body.querySelectorAll("tr.set-row").length > 1) row.remove();
      else {
        row.classList.remove("warmup", "is-done", "is-swiped");
        var tb = row.querySelector("[data-tick-set]");
        if (tb) tb.setAttribute("aria-pressed", "false");
        row.querySelectorAll("input").forEach(function (input) {
          input.value = /_kind$/.test(input.name || "") ? "work" : "";
        });
        row.querySelectorAll("select").forEach(function (sel) { sel.value = "work"; });
      }
      renumber(body);
      recalc();
      afterTickChange();
      return;
    }
    var removeEntry = t.closest("[data-remove-entry]");
    if (removeEntry) {
      removeEntry.closest(".workout-entry").remove();
      recalc();
      afterTickChange();
      return;
    }
    var tickBtn = t.closest("[data-tick-set]");
    if (tickBtn) {
      toggleTick(tickBtn.closest("tr.set-row"));
      return;
    }
    var helpBtn = t.closest("[data-mx-workout-help]");
    if (helpBtn) {
      var panel = document.getElementById("mx-workout-help");
      if (panel) {
        panel.hidden = !panel.hidden;
        helpBtn.setAttribute("aria-expanded", panel.hidden ? "false" : "true");
      }
      return;
    }
    var noteToggle = t.closest("[data-mx-toggle-note]");
    if (noteToggle) {
      var card = noteToggle.closest(".workout-entry");
      var menu = noteToggle.closest("details");
      if (menu) menu.removeAttribute("open");
      if (card) {
        card.classList.add("show-note");
        var input = card.querySelector(".entry-note");
        if (input) input.focus();
      }
    }
  });

  // 选了动作：清空搜索，聚焦新动作的第一个输入框，重新估算
  document.addEventListener("htmx:afterSwap", function (evt) {
    if (!evt.detail.target || evt.detail.target.id !== "workout-entries") return;
    // 导入训练日：名称没填时用训练日对应的名称；导入提示改弹 toast
    var toastMsg = "";
    evt.detail.target.querySelectorAll("[data-workout-name]").forEach(function (marker) {
      var name = form() && form().querySelector("input[name=name]");
      if (name && !name.value) name.value = marker.getAttribute("data-workout-name");
      var msg = (marker.getAttribute("data-template-toast") || "").trim();
      if (msg) toastMsg = msg;
      marker.remove();
    });
    if (toastMsg && window.FitlogToast && typeof window.FitlogToast.show === "function") {
      window.FitlogToast.show(toastMsg, { tone: "info", duration: 3500 });
    }
    var search = document.getElementById("movement-search");
    if (search) search.value = "";
    var results = document.getElementById("pick-results");
    if (results) results.innerHTML = "";
    syncMobileMeta();
    var entries = evt.detail.target.querySelectorAll(".workout-entry");
    var added = entries[entries.length - 1];
    if (added) {
      var first = added.querySelector("tbody input");
      if (first) first.focus();
      added.scrollIntoView({ block: "nearest" });
    }
    recalc();
  });

  // ---------- 保存前的检查（任务 058）：没打勾 → 不保存；填了没打勾 → 问；没计时又没填时长 → 问（A21） ----------
  function confirmAsync(opts) {
    if (typeof window.appConfirm === "function") return window.appConfirm(opts);
    return Promise.resolve(false);
  }

  function resubmit(f, submitter) {
    if (typeof f.requestSubmit === "function") f.requestSubmit(submitter || undefined);
    else f.submit();
  }

  function elapsedTimerMinutes() {
    return Math.max(1, Math.round((Date.now() - timerStart) / 60000));
  }

  function fmtHoursMin(mins) {
    var h = Math.floor(mins / 60), m = mins % 60;
    return h + " 小时" + (m ? " " + m + " 分钟" : "");
  }

  document.addEventListener("submit", function (evt) {
    if (evt.defaultPrevented) return;
    var f = evt.target;
    if (!f || f.id !== "workout-form") return;
    var submitter = evt.submitter || null;
    var stop = function () { evt.preventDefault(); evt.stopImmediatePropagation(); };
    var rows = tickRows();
    if (rows.length) {
      var doneRows = rows.filter(function (tr) { return isDone(tr); });
      if (!doneRows.length) {
        stop();
        toast("还没有完成的组：每做完一组点一下右边的 ✓");
        return;
      }
      if (f.dataset.untickedChecked !== "1") {
        var pending = rows.filter(function (tr) { return !isDone(tr) && rowHasValues(tr); });
        if (pending.length) {
          stop();
          confirmAsync({
            title: "有 " + pending.length + " 组填了但没打勾",
            message: "没打勾的组不会保存。",
            okLabel: "一起保存",
            extraLabel: "只保存打勾的",
            cancelLabel: "返回",
          }).then(function (res) {
            if (res === true) pending.forEach(function (tr) { setDone(tr, true); });
            if (res === true || res === "extra") {
              f.dataset.untickedChecked = "1";
              afterTickChange();
              resubmit(f, submitter);
            }
          });
          return;
        }
      }
    }
    var duration = f.querySelector("input[name=duration]");
    var hasTimer = timerActive();
    if (f.dataset.durationConfirmed !== "1" && !hasTimer && duration && !duration.value.trim()
        && f.getAttribute("data-duration-warning")) {
      stop();
      confirmAsync({
        title: "还没填总时长",
        message: f.getAttribute("data-duration-warning"),
        okLabel: "去填时长",
        cancelLabel: "直接保存",
        cancelValue: "save",
        danger: false,
      }).then(function (res) {
        if (res === "save") {
          f.dataset.durationConfirmed = "1";
          resubmit(f, submitter);
        } else {
          delete f.dataset.untickedChecked;
          if (res === true) {
            var details = duration.closest && duration.closest("details");
            if (details) details.open = true;
            duration.scrollIntoView({ behavior: "smooth", block: "center" });
            duration.focus();
          }
        }
      });
      return;
    }
    // 任务 068：自动计时明显偏短或偏长时，保存前提示并可填写实际用时
    if (f.dataset.timerChecked !== "1" && hasTimer) {
      var summaryEl = document.getElementById("workout-summary");
      var est = summaryEl ? parseInt(summaryEl.getAttribute("data-est-min") || "", 10) : 0;
      if (est > 0) {
        var tMin = elapsedTimerMinutes();
        var tooShort = tMin < est * 0.5;
        var tooLong = tMin > est * 3 && tMin > 180;
        if (tooShort || tooLong) {
          stop();
          var hintEl = document.getElementById("duration-hint");
          var hintBtn = (hintEl && !hintEl.hidden) ? hintEl.querySelector("[data-fill-value]") : null;
          var hintVal = hintBtn ? parseInt(hintBtn.getAttribute("data-fill-value") || "", 10) : 0;
          var prefill = (hintVal >= 1 && hintVal <= 600) ? hintVal : Math.min(600, Math.max(1, est));
          confirmAsync({
            title: tooShort ? ("计时只有 " + tMin + " 分钟") : ("计时 " + fmtHoursMin(tMin)),
            message: tooShort
              ? ("看起来是练完才记的。按记下的组数估算至少约 " + est + " 分钟。")
              : ("可能页面一直开着没关。按记下的组数估算约 " + est + " 分钟。"),
            input: {
              value: String(prefill),
              min: 1,
              max: 600,
              suffix: "分钟",
              label: "实际用时（分钟）",
              error: "请填写 1–600 的整数",
            },
            okLabel: "用这个时长保存",
            extraLabel: "按估算",
            cancelLabel: "计时没错，直接保存",
            cancelValue: "timer",
            danger: false,
          }).then(function (res) {
            if (res && res.action === "ok") {
              if (duration) {
                duration.value = res.value;
                manualDuration = true;
                syncMobileMeta();
                renderTimer();
              }
              f.dataset.timerChecked = "1";
              resubmit(f, submitter);
            } else if (res === "extra") {
              if (duration) duration.value = "";
              f.dataset.skipTimer = "1";
              f.dataset.durationConfirmed = "1";
              f.dataset.timerChecked = "1";
              resubmit(f, submitter);
            } else if (res === "timer") {
              f.dataset.timerChecked = "1";
              resubmit(f, submitter);
            } else {
              delete f.dataset.untickedChecked;
              delete f.dataset.durationConfirmed;
            }
          });
          return;
        }
      }
    }
    var skipTimer = f.dataset.skipTimer === "1";
    delete f.dataset.untickedChecked;
    delete f.dataset.durationConfirmed;
    delete f.dataset.timerChecked;
    delete f.dataset.skipTimer;
    // 真的要提交了：带上计时的分钟数；记下「正在保存」，保存成功跳走后由运动页清掉草稿
    var timerMin = f.querySelector("[data-wk-timer-min]");
    if (timerMin) timerMin.value = (hasTimer && !skipTimer) ? String(elapsedTimerMinutes()) : "";
    leaving = true;
    try { window.sessionStorage.setItem("fitlog_wk_saving", draftKey()); } catch (e) { /* 忽略 */ }
  });

  // 在输入框里按回车不提交整张表单（搜索框里回车选第一个结果）
  document.addEventListener("keydown", function (evt) {
    if (evt.key !== "Enter" || !evt.target.closest || !evt.target.closest("#workout-form")) return;
    if (evt.target.tagName !== "INPUT") return;
    evt.preventDefault();
    if (evt.target.id === "movement-search") {
      var first = document.querySelector("#pick-results .pick");
      if (first) first.click();
    }
  });

  // ======================================================================
  // 任务 058：每组打 ✓、自动计时、草稿、离开提醒
  // ======================================================================
  var REQUIRED = { weight_reps: ["w", "r"], bodyweight_reps: ["r"], time: ["s"], cardio: ["m"] };
  var NEED_TEXT = { weight_reps: "先填重量和次数", bodyweight_reps: "先填次数", time: "先填秒数", cardio: "先填时长" };
  var DRAFT_PREFIX = "fitlog_workout_draft:";
  var DRAFT_MAX_AGE = 24 * 3600 * 1000;
  var timerStart = 0;
  var manualDuration = false;
  var leaving = false;
  var draftTimer = null;
  var guardPushed = false;

  function toast(msg) {
    if (window.FitlogToast && typeof window.FitlogToast.show === "function") window.FitlogToast.show(msg, { tone: "info" });
  }
  function fieldOf(input) { var n = input.name || ""; return n.slice(n.lastIndexOf("_") + 1); }
  function tickRows() { return Array.prototype.slice.call(document.querySelectorAll("#workout-form tr[data-tick-row]")); }
  function isDone(tr) { var d = tr.querySelector("[data-tick-done]"); return Boolean(d && d.value === "1"); }
  function readPh(tr) {
    var el = tr.querySelector("[data-tick-ph]");
    try { return JSON.parse((el && el.value) || "{}") || {}; } catch (e) { return {}; }
  }
  function valueInputs(tr) {
    return Array.prototype.slice.call(tr.querySelectorAll("input[type=number]")).filter(function (i) { return fieldOf(i) !== "rpe"; });
  }
  function rowHasValues(tr) { return valueInputs(tr).some(function (i) { return i.value.trim() !== ""; }); }

  function setDone(tr, on) {
    var d = tr.querySelector("[data-tick-done]");
    if (d) d.value = on ? "1" : "";
    tr.classList.toggle("is-done", on);
    var b = tr.querySelector("[data-tick-set]");
    if (b) b.setAttribute("aria-pressed", on ? "true" : "false");
  }

  function toggleTick(tr) {
    if (!tr) return;
    tr.classList.remove("is-swiped");
    if (isDone(tr)) {
      setDone(tr, false);               // 取消完成：填进去的值保留
    } else {
      var logType = (tr.closest("table") && tr.closest("table").getAttribute("data-log-type")) || "weight_reps";
      var ph = readPh(tr);
      var filled = [];
      valueInputs(tr).forEach(function (input) {
        var f = fieldOf(input);
        if (!input.value.trim() && ph[f]) { input.value = ph[f]; filled.push(input); }
      });
      var byField = {};
      valueInputs(tr).forEach(function (input) { byField[fieldOf(input)] = input.value.trim(); });
      var missing = (REQUIRED[logType] || []).some(function (f) { return !byField[f]; });
      if (missing) {
        filled.forEach(function (input) { input.value = ""; });
        toast(NEED_TEXT[logType] || "先填这一组");
        var first = valueInputs(tr).filter(function (i) { return !i.value.trim(); })[0];
        if (first) first.focus();
        return;
      }
      setDone(tr, true);
    }
    recalc();
    afterTickChange();
  }

  // 加一组：新的一组没打勾、格子空着，上一组的值（填的或占位的）做占位，点 ✓ 就照抄
  function prepareTickCopy(src, copy) {
    var srcPh = readPh(src);
    var ph = {};
    valueInputs(src).forEach(function (input) {
      var f = fieldOf(input);
      var v = input.value.trim() || srcPh[f] || "";
      if (v) ph[f] = v;
    });
    copy.classList.remove("is-done", "is-swiped");
    valueInputs(copy).forEach(function (input) {
      input.value = "";
      var f = fieldOf(input);
      if (ph[f]) input.placeholder = ph[f];
    });
    var phEl = copy.querySelector("[data-tick-ph]");
    if (phEl) phEl.value = JSON.stringify(ph);
    setDone(copy, false);
  }

  function updateDoneCount() {
    var el = document.querySelector("[data-wk-done-count]");
    if (!el) return;
    var rows = tickRows();
    var done = rows.filter(isDone).length;
    el.textContent = done + " / " + rows.length;
  }

  function afterTickChange() {
    updateDoneCount();
    markDirty();
  }

  // ---------- 手机上左滑一组露出「删除」 ----------
  (function initSwipe() {
    var sx = 0, sy = 0, row = null;
    document.addEventListener("touchstart", function (evt) {
      var tr = evt.target.closest ? evt.target.closest("#workout-form tr[data-tick-row]") : null;
      document.querySelectorAll("#workout-form tr.is-swiped").forEach(function (r) { if (r !== tr) r.classList.remove("is-swiped"); });
      if (!tr || !evt.touches || evt.touches.length !== 1) { row = null; return; }
      row = tr; sx = evt.touches[0].clientX; sy = evt.touches[0].clientY;
    }, { passive: true });
    document.addEventListener("touchend", function (evt) {
      if (!row || !evt.changedTouches || !evt.changedTouches.length) return;
      var dx = evt.changedTouches[0].clientX - sx;
      var dy = evt.changedTouches[0].clientY - sy;
      if (Math.abs(dx) > 45 && Math.abs(dy) < 30) row.classList.toggle("is-swiped", dx < 0);
      row = null;
    }, { passive: true });
  })();

  // ---------- 自动计时（只在新建训练时；手动填了时长就停，药丸显示手填的值） ----------
  function timerActive() {
    var f = form();
    if (!f || !f.hasAttribute("data-wk-timer") || !timerStart) return false;
    var dur = f.querySelector("input[name=duration]");
    return !(dur && dur.value.trim());
  }

  function fmtElapsed(ms) {
    var sec = Math.max(0, Math.floor(ms / 1000));
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    var mm = (h ? (m < 10 ? "0" : "") : "") + m;
    return (h ? h + ":" : "") + mm + ":" + (s < 10 ? "0" : "") + s;
  }

  function renderTimer() {
    var f = form();
    if (!f) return;
    var el = f.querySelector("[data-wk-timer-text]");
    var wrap = f.querySelector(".mx-pill-dur");
    var on = timerActive();
    if (wrap) wrap.classList.toggle("has-timer", on);
    if (!el) return;
    el.hidden = !on;
    if (on && !document.hidden) el.textContent = "⏱ " + fmtElapsed(Date.now() - timerStart);
  }

  // ---------- 草稿（localStorage，防抖 500ms） ----------
  function draftKey() { var f = form(); return f ? DRAFT_PREFIX + (f.getAttribute("data-wk-key") || "") : ""; }

  function markDirty() {
    var f = form();
    if (!f) return;
    f.setAttribute("data-dirty", "1");
    f.setAttribute("data-wk-dirty", "1");      // 自己的标记：data-dirty 会被别处的 htmx 请求清掉
    pushGuard();
    clearTimeout(draftTimer);
    draftTimer = setTimeout(saveDraft, 500);
  }

  function saveDraft() {
    var f = form();
    if (!f || leaving || f.getAttribute("data-wk-dirty") !== "1") return;
    try {
      var data = new URLSearchParams(new FormData(f));
      data.delete("q");
      window.localStorage.setItem(draftKey(), JSON.stringify({
        v: 1, form: data.toString(), savedAt: Date.now(), timerStart: timerStart || 0, manual: manualDuration,
      }));
    } catch (e) { /* 存不下就算了 */ }
  }

  function clearDraft() {
    try { window.localStorage.removeItem(draftKey()); } catch (e) { /* 忽略 */ }
  }

  function readDraft() {
    try {
      var raw = window.localStorage.getItem(draftKey());
      return raw ? JSON.parse(raw) : null;
    } catch (e) { return null; }
  }

  function hhmm(ts) {
    var d = new Date(ts);
    return (d.getHours() < 10 ? "0" : "") + d.getHours() + ":" + (d.getMinutes() < 10 ? "0" : "") + d.getMinutes();
  }

  function restoreDraft(draft) {
    var f = form();
    var box = document.getElementById("workout-entries");
    if (!f || !box || !draft || !draft.form) return;
    fetch("/exercise/workout/restore", { method: "POST", body: new URLSearchParams(draft.form), credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("http " + r.status); return r.text(); })
      .then(function (html) {
        box.innerHTML = html;
        if (window.htmx) window.htmx.process(box);
        var params = new URLSearchParams(draft.form);
        ["date", "duration", "name"].forEach(function (n) {
          var input = f.querySelector("input[name=" + n + "]");
          if (input && params.has(n)) input.value = params.get(n);
        });
        f.setAttribute("data-dirty", "1");
        f.setAttribute("data-wk-dirty", "1");
        pushGuard();
        var hint = document.getElementById("duration-hint");
        if (hint) hint.hidden = true;            // 「上次用时」是按打开页面时的训练日算的，和恢复的内容不一定对得上
        var bar = document.querySelector("[data-wk-draft-bar]");
        var text = document.querySelector("[data-wk-draft-text]");
        if (text) text.textContent = "已恢复上次没保存的训练（" + hhmm(draft.savedAt || Date.now()) + "）";
        if (bar) bar.hidden = false;
        syncMobileMeta();
        renderTimer();
        updateDoneCount();
        recalc();
      })
      .catch(function () { /* 恢复失败就当没有草稿 */ });
  }

  // ---------- 离开提醒：点链接、返回键 / 返回手势 ----------
  function isDirty() { var f = form(); return Boolean(f && f.getAttribute("data-wk-dirty") === "1" && !leaving); }

  function pushGuard() {
    if (guardPushed || !window.history || !window.history.pushState) return;
    guardPushed = true;
    try { window.history.pushState({ wkGuard: 1 }, "", window.location.href); } catch (e) { guardPushed = false; }
  }

  function askLeave() {
    return confirmAsync({
      title: "训练还没保存",
      message: "先离开的话，下次打开记录训练页会自动恢复。",
      okLabel: "保存",
      extraLabel: "放弃",
      extraDanger: true,
      cancelLabel: "先离开（保留草稿）",
      cancelValue: "leave",
    });
  }

  function handleLeaveChoice(res, go) {
    var f = form();
    if (res === true) {
      if (f) resubmit(f, f.querySelector("[data-save]"));
      return;
    }
    if (res === "extra") clearDraft();
    if (res === "extra" || res === "leave") {
      if (res === "leave") saveDraft();
      leaving = true;
      go();
    }
  }

  document.addEventListener("click", function (evt) {
    if (!isDirty() || evt.defaultPrevented) return;
    var a = evt.target.closest ? evt.target.closest("a[href]") : null;
    if (!a || a.target === "_blank" || a.hasAttribute("download")) return;
    var href = a.getAttribute("href") || "";
    if (!href || href.charAt(0) === "#" || /^javascript:/i.test(href)) return;
    if (a.closest("#workout-form") && !a.closest(".form-actions") && !a.closest(".page-head")) return;
    evt.preventDefault();
    evt.stopImmediatePropagation();
    askLeave().then(function (res) { handleLeaveChoice(res, function () { window.location.href = a.href; }); });
  }, true);

  window.addEventListener("popstate", function (evt) {
    // 回到自己压的那一项（比如确认框关闭时退掉它自己那一项）不算离开
    if (evt.state && evt.state.wkGuard) return;
    if (!guardPushed) return;
    guardPushed = false;
    if (!isDirty()) { window.history.back(); return; }
    askLeave().then(function (res) {
      if (res === true || res === "extra" || res === "leave") {
        handleLeaveChoice(res, function () { window.history.back(); });
      } else {
        pushGuard();                     // 点遮罩 / 关闭：留在这一页
      }
    });
  });

  document.addEventListener("click", function (evt) {
    if (evt.target.closest && evt.target.closest("[data-wk-draft-discard]")) {
      clearDraft();
      leaving = true;
      window.location.reload();
    }
  });

  // 用户改了任何格子 / 名称 / 日期 / 时长：算作有改动
  document.addEventListener("input", function (evt) {
    var t = evt.target;
    if (!t || !t.closest || !t.closest("#workout-form") || t.id === "movement-search") return;
    if (t.name === "duration") { manualDuration = Boolean(t.value.trim()); renderTimer(); }
    markDirty();
  });
  document.addEventListener("change", function (evt) {
    var t = evt.target;
    if (t && t.closest && t.closest("#workout-form") && t.id !== "movement-search") markDirty();
  });
  document.addEventListener("htmx:afterSwap", function (evt) {
    if (evt.detail.target && evt.detail.target.id === "workout-entries") { updateDoneCount(); markDirty(); }
  });
  document.addEventListener("htmx:afterRequest", function () {
    var f = form();
    if (f && f.getAttribute("data-wk-dirty") === "1" && !leaving) f.setAttribute("data-dirty", "1");
  });
  window.addEventListener("pagehide", function () { if (isDirty()) saveDraft(); });

  function initWorkoutPage() {
    var f = form();
    if (!f || f.getAttribute("data-wk-ready") === "1") return;
    f.setAttribute("data-wk-ready", "1");
    var key = draftKey();
    var savingKey = "";
    try { savingKey = window.sessionStorage.getItem("fitlog_wk_saving") || ""; } catch (e) { savingKey = ""; }
    var draft = readDraft();
    var isNew = f.getAttribute("data-wk-mode") === "new";
    if (draft && isNew && Date.now() - (draft.savedAt || 0) > DRAFT_MAX_AGE) { clearDraft(); draft = null; }
    if (f.hasAttribute("data-wk-timer")) {
      timerStart = (draft && draft.timerStart) || Date.now();
      setInterval(renderTimer, 1000);
      document.addEventListener("visibilitychange", renderTimer);
    }
    var dur = f.querySelector("input[name=duration]");
    manualDuration = Boolean(dur && dur.value.trim());
    if (savingKey === key) {
      // 刚才保存没成功（服务端报错重画了表单）：表单内容以服务端为准，只接上计时
      try { window.sessionStorage.removeItem("fitlog_wk_saving"); } catch (e) { /* 忽略 */ }
      if (draft) { f.setAttribute("data-dirty", "1"); f.setAttribute("data-wk-dirty", "1"); pushGuard(); }
    } else if (draft) {
      restoreDraft(draft);
    }
    renderTimer();
    updateDoneCount();
  }

  document.addEventListener("fitlog:main-swapped", function () { syncMobileMeta(); initWorkoutPage(); });
  syncMobileMeta();
  initWorkoutPage();
})();
