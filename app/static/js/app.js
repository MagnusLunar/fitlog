// fitlog 前端脚本：只做 HTMX 的全局错误提示，业务逻辑都在服务端。
(function () {
  "use strict";

  var toastTimer = null;

  function hideToast() {
    var el = document.getElementById("toast");
    clearTimeout(toastTimer);
    toastTimer = null;
    if (el) {
      el.hidden = true;
      el.innerHTML = "";
      el.classList.remove("is-info");
    }
  }

  function showToast(message, opts) {
    var el = document.getElementById("toast");
    if (!el) return;
    opts = opts || {};
    var tone = opts.tone || "err";
    var duration = typeof opts.duration === "number" ? opts.duration : 5000;
    el.innerHTML = "";
    el.classList.toggle("is-info", tone === "info");
    el.setAttribute("role", tone === "info" ? "status" : "alert");
    var msgSpan = document.createElement("span");
    msgSpan.className = "toast-msg";
    msgSpan.textContent = message;
    el.appendChild(msgSpan);
    if (opts.actionLabel && typeof opts.onAction === "function") {
      var actBtn = document.createElement("button");
      actBtn.type = "button";
      actBtn.className = "toast-action";
      actBtn.textContent = opts.actionLabel;
      actBtn.addEventListener("click", function () { opts.onAction(actBtn); });
      el.appendChild(actBtn);
    }
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = duration > 0 ? setTimeout(hideToast, duration) : null;
  }

  function queueToast(payload) {
    try {
      var data = typeof payload === "string" ? { message: payload, tone: "info" } : payload;
      window.sessionStorage.setItem("fitlog_toast", JSON.stringify(data));
    } catch (e) { /* 忽略隐私模式限制 */ }
  }

  window.FitlogToast = { show: showToast, hide: hideToast, queue: queueToast };

  // 服务端返回 4xx / 5xx（且没有要求跳转）时给出提示，页面保持原样
  document.addEventListener("htmx:responseError", function (evt) {
    var xhr = evt.detail.xhr;
    if (xhr && xhr.getResponseHeader("HX-Redirect")) return;
    var status = xhr ? xhr.status : 0;
    if (status === 403) showToast("请求被拒绝（403）。请刷新页面后重试。");
    else showToast("操作失败（HTTP " + status + "）。请稍后重试。");
  });

  // 网络不通 / 服务未启动
  document.addEventListener("htmx:sendError", function () {
    showToast("无法连接服务器，请检查网络或确认热量账本正在运行。");
  });

  document.addEventListener("htmx:timeout", function () {
    showToast("请求超时，请重试。");
  });

  // 局部刷新后把光标放到带 data-autofocus 的可见输入框（连续录入用；手机端抽屉收起时不聚焦隐藏框）
  document.addEventListener("htmx:afterSettle", function () {
    var el = document.querySelector("[data-autofocus]");
    if (el) {
      el.removeAttribute("data-autofocus");
      if (el.offsetParent !== null) el.focus();
    }
  });

  // ---------- 上下文日期与短日期格式（以服务端 data-today 为准，避免客户端时区偏差） ----------
  var CN_WEEKDAYS = "日一二三四五六";

  function getAppToday() {
    var d = document.body && document.body.getAttribute("data-today");
    if (d && /^\d{4}-\d{2}-\d{2}$/.test(d)) return d;
    // 兜底（正常不会走到：body 总有 data-today）：浏览器当前时间减去「一天从几点开始」，和服务端的「今天」一致
    var now = new Date(Date.now() - dayStartHours() * 3600 * 1000);
    var m = now.getMonth() + 1;
    var day = now.getDate();
    return now.getFullYear() + "-" + (m < 10 ? "0" : "") + m + "-" + (day < 10 ? "0" : "") + day;
  }

  function dayStartHours() {
    var h = Number(document.body && document.body.getAttribute("data-day-start"));
    return isFinite(h) && h > 0 ? h : 0;
  }

  function tzOffsetMinutes() {
    var raw = document.body ? document.body.getAttribute("data-tz-offset") : null;
    if (raw === null || raw === "") return null;
    var n = Number(raw);
    return isFinite(n) ? n : null;
  }

  function serverNowParts() {
    var offset = tzOffsetMinutes();
    if (offset !== null) {
      var d = new Date(Date.now() + offset * 60000);
      return {
        year: d.getUTCFullYear(),
        month: d.getUTCMonth() + 1,
        day: d.getUTCDate(),
        hour: d.getUTCHours(),
      };
    }
    var local = new Date();
    return {
      year: local.getFullYear(),
      month: local.getMonth() + 1,
      day: local.getDate(),
      hour: local.getHours(),
    };
  }

  // 默认餐次规则必须与 app/services/diary.py 的 default_meal() 一致，改规则要两边一起改
  function currentDefaultMeal() {
    var hour = serverNowParts().hour;
    if (hour < Math.max(4, dayStartHours())) return "night";
    if (hour < 10) return "breakfast";
    if (hour < 11) return "snack_am";
    if (hour < 14) return "lunch";
    if (hour < 17) return "snack";
    if (hour < 21) return "dinner";
    return "night";
  }

  function readMealLabels() {
    var el = document.getElementById("plus-sheet");
    if (!el) return {};
    try {
      return JSON.parse(el.getAttribute("data-meal-labels") || "{}") || {};
    } catch (e) {
      return {};
    }
  }

  function getPageCtxDate() {
    var today = getAppToday();
    var el = document.querySelector("[data-ctx-date]");
    var val = el ? (el.getAttribute("data-ctx-date") || "").trim() : "";
    if (!/^\d{4}-\d{2}-\d{2}$/.test(val)) return today;
    if (val > today) return today;
    return val;
  }

  function formatShortDate(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec((iso || "").trim());
    if (!m) return iso || "";
    return Number(m[2]) + "/" + Number(m[3]);
  }

  function formatShortDateWeekday(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec((iso || "").trim());
    if (!m) return iso || "";
    var dt = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    return Number(m[2]) + "/" + Number(m[3]) + " 周" + CN_WEEKDAYS[dt.getDay()];
  }

  // ---------- 通用确认参数提取 ----------
  function confirmOptsFromEl(el, fallbackMsg) {
    var title = (el && el.getAttribute("data-confirm-title")) || "确定吗？";
    var okLabel = (el && el.getAttribute("data-confirm-ok")) || "确定";
    var dangerAttr = el ? el.getAttribute("data-confirm-danger") : null;
    var danger = dangerAttr === "1" || dangerAttr === "true";
    return {
      title: title,
      message: fallbackMsg || "",
      okLabel: okLabel,
      cancelLabel: "取消",
      danger: danger,
    };
  }

  // ---------- 带确认的普通表单：<form data-confirm="..."> / <button type="submit" data-confirm="..."> ----------
  document.addEventListener("submit", function (evt) {
    if (evt.defaultPrevented) return;
    var form = evt.target;
    if (!form || form.tagName !== "FORM") return;
    if (form.dataset.confirmPassed === "1") {
      delete form.dataset.confirmPassed;
      return;
    }
    var submitter = evt.submitter || null;
    var confirmEl = (submitter && submitter.getAttribute && submitter.getAttribute("data-confirm"))
      ? submitter
      : (form.getAttribute && form.getAttribute("data-confirm") ? form : null);
    if (!confirmEl) return;
    var message = confirmEl.getAttribute("data-confirm");
    if (!message) return;
    evt.preventDefault();
    evt.stopImmediatePropagation();
    appConfirm(confirmOptsFromEl(confirmEl, message)).then(function (ok) {
      if (!ok) return;
      form.dataset.confirmPassed = "1";
      if (typeof form.requestSubmit === "function") {
        if (submitter && form.contains(submitter)) form.requestSubmit(submitter);
        else form.requestSubmit();
      } else {
        form.submit();
      }
    });
  });

  // ---------- 接管 htmx 的 hx-confirm ----------
  document.addEventListener("htmx:confirm", function (evt) {
    var detail = evt && evt.detail;
    if (!detail || !detail.question) return;
    evt.preventDefault();
    var el = detail.elt || evt.target;
    appConfirm(confirmOptsFromEl(el, detail.question)).then(function (ok) {
      if (ok && typeof detail.issueRequest === "function") {
        detail.issueRequest(true);
      }
    });
  });

  // ---------- 统一表单校验提示（替换浏览器自带灰色气泡） ----------
  var invalidScrollPending = false;

  function extractFieldLabel(el) {
    if (!el) return "";
    var explicit = el.getAttribute("aria-label");
    var labelEl = null;
    if (el.id) {
      try { labelEl = document.querySelector('label[for="' + el.id.replace(/"/g, '\\"') + '"]'); } catch (e) { labelEl = null; }
    }
    if (!labelEl && el.closest) labelEl = el.closest("label");
    if (labelEl) {
      var parts = [];
      labelEl.childNodes.forEach(function (node) {
        if (node.nodeType === 3) {
          var t = node.textContent.trim();
          if (t) parts.push(t);
        } else if (node.nodeType === 1 && !node.matches("input, select, textarea, button, small, .field-err, .visually-hidden, .tag, .unit, .mx-mob-only, .mx-dur-ph, .mx-dur-unit, .w-unit-wrap, .w-in-unit, .date-short-wrap, .date-short-btn, .nutri-in-wrap, .nutri-in-u, .nutri-lbl-opt")) {
          var st = node.textContent.trim();
          if (st) parts.push(st);
        }
      });
      var joined = parts.join("").replace(/[（(][^）)]*[）)]\s*$/, "").replace(/[:：\s]+$/, "").trim();
      if (joined) return joined;
    }
    if (explicit) return explicit.trim();
    var ph = el.getAttribute("placeholder");
    if (ph) return ph.trim();
    return "";
  }

  function buildValidationMessage(el) {
    var custom = el.getAttribute("data-err");
    if (custom) return custom;
    var v = el.validity;
    var label = extractFieldLabel(el);
    if (v) {
      if (v.valueMissing) {
        if (label) {
          var isChoice = el.tagName === "SELECT" || el.type === "file" || el.type === "checkbox" || el.type === "radio";
          return (isChoice ? "请选择" : "请填写") + label;
        }
        return "请填写这一项";
      }
      if (v.rangeUnderflow && el.min !== "") {
        return (label || "数值") + "不能小于 " + el.min;
      }
      if (v.rangeOverflow && el.max !== "") {
        return (label || "数值") + "不能大于 " + el.max;
      }
      if (v.tooShort && el.minLength > 0) {
        return (label || "内容") + "至少需要 " + el.minLength + " 个字符";
      }
      if (v.tooLong && el.maxLength > 0) {
        return (label || "内容") + "最多 " + el.maxLength + " 个字符";
      }
      if (v.typeMismatch || v.badInput || v.stepMismatch) {
        return (label || "这一项") + "格式不正确";
      }
    }
    return el.validationMessage || "请检查这一项";
  }

  function fieldErrAnchor(el) {
    if (!el || !el.closest) return el;
    var wrap = el.closest(".grams-field, .md-op-gbox, .food-picker, .drink-pct-wrap, .w-unit-wrap, .date-short-wrap, .nutri-in-wrap");
    return wrap || el;
  }

  function clearFieldInvalid(el) {
    if (!el) return;
    el.classList.remove("is-invalid");
    el.removeAttribute("aria-invalid");
    var anchor = fieldErrAnchor(el);
    var next = anchor && anchor.nextElementSibling;
    if (next && next.classList && next.classList.contains("field-err") && (!next._forField || next._forField === el)) {
      next.remove();
    }
  }

  function showFieldInvalid(el, message) {
    clearFieldInvalid(el);
    el.classList.add("is-invalid");
    el.setAttribute("aria-invalid", "true");
    var err = document.createElement("small");
    err.className = "field-err";
    err.setAttribute("role", "alert");
    err.textContent = message;
    err._forField = el;
    var anchor = fieldErrAnchor(el);
    if (anchor && anchor.parentNode) {
      anchor.parentNode.insertBefore(err, anchor.nextSibling);
    }
  }

  // 非 submit 触发的 htmx 后台预览 / 筛选表单（如 load / change / input / recalc）：
  // HTMX 默认会对任何 <form> 调用 checkValidity() 并派发 invalid 事件，导致页面刚打开或输入中途提前冒出红字，
  // 还会拦截预览请求。在 htmx:trigger 时临时跳过这类表单的 HTMX 内置校验，随后立即恢复，用户真正提交时照常校验。
  function isBackgroundHtmxForm(el) {
    if (!el || el.tagName !== "FORM") return false;
    var trig = el.getAttribute("hx-trigger") || el.getAttribute("data-hx-trigger");
    if (!trig) return false;
    return !/(?:^|,)\s*submit(?:\s|$|\[|,)/.test(trig);
  }

  function restoreBgNoValidate(form) {
    if (!form || !form._fitlogBgNoValidate) return;
    form.noValidate = Boolean(form._fitlogPrevNoValidate);
    delete form._fitlogBgNoValidate;
    delete form._fitlogPrevNoValidate;
  }

  document.addEventListener("htmx:trigger", function (evt) {
    var form = evt.target;
    if (!isBackgroundHtmxForm(form)) return;
    if (!form._fitlogBgNoValidate) {
      form._fitlogPrevNoValidate = form.noValidate;
      form._fitlogBgNoValidate = true;
      form.noValidate = true;
      Promise.resolve().then(function () { restoreBgNoValidate(form); });
    }
  });

  document.addEventListener("htmx:configRequest", function (evt) {
    restoreBgNoValidate(evt.target);
  });

  document.addEventListener("invalid", function (evt) {
    var el = evt.target;
    if (!el || !el.validity) return;
    evt.preventDefault();
    var msg = buildValidationMessage(el);
    showFieldInvalid(el, msg);
    if (!invalidScrollPending) {
      invalidScrollPending = true;
      var firstEl = el;
      setTimeout(function () {
        invalidScrollPending = false;
        if (!firstEl || !firstEl.isConnected) return;
        var details = firstEl.closest && firstEl.closest("details");
        if (details) details.open = true;
        try { firstEl.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (e) { /* 忽略 */ }
        try { firstEl.focus(); } catch (e) { /* 忽略 */ }
      }, 0);
    }
  }, true);

  document.addEventListener("input", function (evt) {
    var el = evt.target;
    if (el && el.classList && el.classList.contains("is-invalid")) {
      clearFieldInvalid(el);
    }
  }, true);

  document.addEventListener("change", function (evt) {
    var el = evt.target;
    if (el && el.classList && el.classList.contains("is-invalid")) {
      clearFieldInvalid(el);
    }
  }, true);

  // ---------- 后端轻删除 / 复制后的「撤销」提示（HX-Trigger: fitlog:undo） ----------
  function refreshAfterUndo(data) {
    var diaryDay = document.getElementById("diary-day");
    if (diaryDay && window.htmx) {
      var d = (data && data.date) || diaryDay.getAttribute("data-ctx-date") || "";
      window.htmx.ajax("GET", "/diary/day" + (d ? "?date=" + encodeURIComponent(d) : ""), {
        target: "#diary-day",
        swap: "outerHTML",
      });
      showToast("已恢复", { tone: "info" });
      return;
    }
    var weightBody = document.getElementById("weight-body");
    if (weightBody && window.htmx) {
      var qp = new URLSearchParams();
      var r = weightBody.getAttribute("data-range");
      var m = weightBody.getAttribute("data-month");
      var dayAttr = weightBody.getAttribute("data-day") || (data && data.date) || "";
      if (r) qp.set("range", r);
      if (m) qp.set("month", m);
      if (dayAttr) qp.set("day", dayAttr);
      var qs = qp.toString();
      window.htmx.ajax("GET", "/weight/body" + (qs ? "?" + qs : ""), {
        target: "#weight-body",
        swap: "outerHTML",
      });
      showToast("已恢复", { tone: "info" });
      return;
    }
    try {
      window.sessionStorage.setItem("fitlog_restore_scroll", String(window.scrollY || 0));
    } catch (e) { /* 忽略 */ }
    queueToast({ message: "已恢复", tone: "info" });
    window.location.reload();
  }

  function performUndoToken(token, btn) {
    if (!token) return;
    if (btn) btn.disabled = true;
    clearTimeout(toastTimer);
    fetch("/undo/" + encodeURIComponent(String(token)), {
      method: "POST",
      credentials: "same-origin",
    }).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        return { ok: resp.ok, data: data };
      });
    }).then(function (res) {
      if (!res.ok || !res.data || !res.data.ok) {
        showToast((res.data && res.data.message) || "已超过撤销时间");
        return;
      }
      refreshAfterUndo(res.data);
    }).catch(function () {
      showToast("撤销失败，请稍后重试。");
    });
  }

  document.addEventListener("fitlog:undo", function (evt) {
    var detail = evt && evt.detail;
    if (!detail || !detail.token) return;
    showToast(detail.message || "已删除", {
      tone: "info",
      duration: 6000,
      actionLabel: "撤销",
      onAction: function (btn) { performUndoToken(detail.token, btn); },
    });
  });

  // 恢复整页刷新后的滚动位置
  try {
    var savedScroll = window.sessionStorage.getItem("fitlog_restore_scroll");
    if (savedScroll !== null) {
      window.sessionStorage.removeItem("fitlog_restore_scroll");
      var sy = Number(savedScroll);
      if (isFinite(sy) && sy > 0) {
        requestAnimationFrame(function () { window.scrollTo(0, sy); });
      }
    }
  } catch (e) { /* 忽略 */ }

  // ---------- 子页面顶部「‹ 返回」：来源页同源且路径等于目标列表页（不是当前页自己）时走 history.back() ----------
  function normPathname(p) {
    return p && p.length > 1 ? p.replace(/\/+$/, "") : (p || "/");
  }

  // 通过 data-replace-history 做 location.replace 后，新页面的 document.referrer 会变成被替换掉的编辑页；
  // 用 sessionStorage 传递进入编辑页之前的逻辑来源路径，确保保存多次后点「‹ 上一级」依然走 history.back()。
  var REPLACE_REF_KEY = "fitlog_replace_ref";
  var effectiveRefPath = "";
  (function initEffectiveRef() {
    var curPath = normPathname(window.location.pathname);
    try {
      var raw = window.sessionStorage.getItem(REPLACE_REF_KEY);
      if (raw) {
        window.sessionStorage.removeItem(REPLACE_REF_KEY);
        var data = JSON.parse(raw);
        if (data && data.to === curPath && typeof data.ref === "string") {
          effectiveRefPath = data.ref;
          return;
        }
      }
    } catch (e) { /* 忽略隐私模式限制 */ }
    if (document.referrer) {
      try {
        var ref = new URL(document.referrer);
        if (ref.origin === window.location.origin) {
          effectiveRefPath = normPathname(ref.pathname);
        }
      } catch (e) { /* 忽略 */ }
    }
  })();

  function saveReplaceRef(nextUrl) {
    try {
      var target = new URL(nextUrl, window.location.href);
      if (target.origin !== window.location.origin) return;
      window.sessionStorage.setItem(REPLACE_REF_KEY, JSON.stringify({
        to: normPathname(target.pathname),
        ref: effectiveRefPath,
      }));
    } catch (e) { /* 忽略隐私模式限制 */ }
  }

  document.addEventListener("click", function (evt) {
    if (evt.defaultPrevented || evt.button !== 0 || evt.metaKey || evt.ctrlKey || evt.shiftKey || evt.altKey) return;
    var link = evt.target.closest && evt.target.closest("a.back-link[data-back-href], a.mx-back[data-back-href]");
    if (!link || !effectiveRefPath || window.history.length <= 1) return;
    try {
      var target = new URL(link.getAttribute("data-back-href"), window.location.href);
      var targetPath = normPathname(target.pathname);
      var curPath = normPathname(window.location.pathname);
      if (effectiveRefPath === targetPath && effectiveRefPath !== curPath) {
        evt.preventDefault();
        window.history.back();
      }
    } catch (e) { /* 无法解析目标地址时走默认 href */ }
  });

  // ---------- 通用 ⓘ 说明折叠、平滑锚点滚动、展开全部与手机默认收起 ----------
  function isMobileViewport() {
    return Boolean(window.matchMedia && window.matchMedia("(max-width: 640px)").matches);
  }

  function applyMobileCollapse(root) {
    if (!isMobileViewport()) return;
    (root || document).querySelectorAll("details[data-mob-collapse][open]").forEach(function (d) {
      if (d.dataset.mobCollapsedInit) return;
      d.dataset.mobCollapsedInit = "1";
      d.removeAttribute("open");
    });
  }
  applyMobileCollapse(document);
  document.addEventListener("htmx:afterSettle", function () { applyMobileCollapse(document); });
  document.addEventListener("fitlog:main-swapped", function () { applyMobileCollapse(document); });

  document.addEventListener("click", function (evt) {
    if (!evt.target || !evt.target.closest) return;
    var infoBtn = evt.target.closest("[data-info-toggle]");
    if (infoBtn) {
      evt.preventDefault();
      evt.stopPropagation();
      var raw = (infoBtn.getAttribute("data-info-toggle") || "").trim();
      var ids = raw ? raw.split(/\s+/) : [];
      var panels = [];
      ids.forEach(function (id) {
        var el = document.getElementById(id);
        if (el) panels.push(el);
      });
      if (!panels.length) return;
      var open = panels[0].getAttribute("data-info-open") !== "true";
      panels.forEach(function (panel) {
        panel.setAttribute("data-info-open", open ? "true" : "false");
        if (panel.hasAttribute("data-info-hidden")) panel.hidden = !open;
      });
      infoBtn.setAttribute("aria-expanded", open ? "true" : "false");
      infoBtn.classList.toggle("is-open", open);
      return;
    }
    var tipInSummary = evt.target.closest("summary .info-tip-panel");
    if (tipInSummary && !evt.target.closest("a")) {
      evt.preventDefault();
      evt.stopPropagation();
      return;
    }
    var smoothLink = evt.target.closest("a[data-smooth-scroll]");
    if (smoothLink) {
      var href = smoothLink.getAttribute("href") || "";
      if (href.charAt(0) === "#" && href.length > 1) {
        var el = document.getElementById(href.slice(1));
        if (el) {
          evt.preventDefault();
          el.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      }
      return;
    }
    var expandBtn = evt.target.closest("[data-expand-btn]");
    if (expandBtn) {
      var key = expandBtn.getAttribute("data-expand-btn");
      var box = key ? document.querySelector('[data-expand-box="' + key + '"]') : null;
      if (!box) return;
      var expanded = box.classList.toggle("is-expanded");
      expandBtn.setAttribute("aria-expanded", expanded ? "true" : "false");
      expandBtn.textContent = expanded
        ? (expandBtn.getAttribute("data-label-open") || "收起")
        : (expandBtn.getAttribute("data-label-closed") || "展开全部");
      return;
    }
    var moreBtn = evt.target.closest("[data-measure-toggle]");
    if (moreBtn) {
      var mbox = moreBtn.closest(".w-measure");
      if (!mbox) return;
      var mexp = mbox.classList.toggle("is-expanded");
      var total = moreBtn.getAttribute("data-total") || "";
      moreBtn.setAttribute("aria-expanded", mexp ? "true" : "false");
      moreBtn.textContent = mexp ? "收起" : ("展开全部（" + total + " 条）");
    }
  });

  // ---------- 404 页面等「返回上一页」按钮 ----------
  document.addEventListener("click", function (evt) {
    var btn = evt.target.closest && evt.target.closest("[data-history-back]");
    if (!btn) return;
    if (window.history.length > 1) window.history.back();
    else window.location.href = "/";
  });

  // ---------- 日期跳转：<input type="date" data-goto="/diary?date="> ----------
  document.addEventListener("change", function (evt) {
    var prefix = evt.target.getAttribute && evt.target.getAttribute("data-goto");
    if (prefix && evt.target.value) window.location.href = prefix + encodeURIComponent(evt.target.value);
  });

  // ---------- 食物选择器 ----------
  function closeResults(picker) {
    var box = picker.querySelector(".picker-results");
    if (box) box.innerHTML = "";
  }

  // ---------- 常用份量：逐条添加时选好食物后，克数旁边出现"1 个 (50 g)"按钮 ----------
  function showPortions(picker, json) {
    var form = picker.closest("form");
    var box = form ? form.querySelector(".portion-chips") : null;
    if (!box) return;
    box.innerHTML = "";
    var portions = [];
    try { portions = json ? JSON.parse(json) : []; } catch (e) { portions = []; }
    portions.forEach(function (p) {
      var chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip";
      chip.setAttribute("data-grams", p.grams);
      chip.textContent = p.label + "（" + (+p.grams) + " g）";
      box.appendChild(chip);
    });
  }

  document.addEventListener("click", function (evt) {
    var chip = evt.target.closest && evt.target.closest(".portion-chips .chip");
    if (!chip) return;
    var input = chip.closest("form").querySelector("input[name='grams']");
    if (input) { input.value = chip.getAttribute("data-grams"); input.focus(); }
  });

  // ---------- 食物表单 / 快速录入：「饮品，计入饮水」勾选联动 ----------
  document.addEventListener("change", function (evt) {
    var box = evt.target;
    if (!box || !box.hasAttribute || !box.hasAttribute("data-drink-toggle")) return;
    var group = box.closest("[data-drink-group]");
    if (!group) return;
    var input = group.querySelector("[data-drink-pct]");
    var wrap = input && input.closest(".drink-pct-wrap");
    if (!input) return;
    input.disabled = !box.checked;
    if (wrap) wrap.classList.toggle("is-disabled", !box.checked);
    if (box.checked) {
      if (!input.value) input.value = "90";
      input.focus();
      input.select();
    }
  });

  // ---------- 表格的"全选本页"：<input type="checkbox" data-check-all="ids"> ----------
  document.addEventListener("change", function (evt) {
    var name = evt.target.getAttribute && evt.target.getAttribute("data-check-all");
    if (!name) return;
    var form = evt.target.closest("form");
    form.querySelectorAll("input[type=checkbox][name='" + name + "']").forEach(function (box) {
      box.checked = evt.target.checked;
    });
  });

  // 表格的批量操作栏：勾选了才出现，并显示勾了几项
  document.addEventListener("change", function (evt) {
    var t = evt.target;
    if (!t || t.type !== "checkbox" || !t.closest) return;
    var form = t.closest("form");
    var bar = form && form.querySelector(".bulk-bar");
    if (!bar) return;
    var n = form.querySelectorAll("input[type=checkbox][name='ids']:checked").length;
    form.classList.toggle("has-checked", n > 0);
    var count = bar.querySelector(".bulk-count");
    if (count) count.textContent = n ? "已选 " + n + " 项" : "";
  });

  function choose(button) {
    var picker = button.closest(".food-picker");
    var id = button.getAttribute("data-id");
    if (picker.hasAttribute("data-qty-sheet") && plusQtySheet && plusQtyScrim) {
      closeResults(picker);
      var searchInput = picker.querySelector(".picker-search");
      var valInput = picker.querySelector(".picker-value");
      if (searchInput) searchInput.value = "";
      if (valInput) valInput.value = "";
      var form = picker.closest("form");
      var diaryDayEl = document.getElementById("diary-day");
      var dateInput = form && form.querySelector('input[name="date"]');
      var mealSel = form && form.querySelector('[name="meal"]');
      var targetDate = (dateInput && dateInput.value) || (diaryDayEl && diaryDayEl.getAttribute("data-ctx-date")) || "";
      var targetMeal = mealSel ? mealSel.value : "";
      if (openMultiEdit("diary", id, { date: targetDate, meal: targetMeal })) return;
      openPlusQtySheet(id, { date: targetDate, meal: targetMeal });
      return;
    }
    picker.querySelector(".picker-value").value = id;
    picker.querySelector(".picker-search").value = button.getAttribute("data-label");
    closeResults(picker);

    var postUrl = picker.getAttribute("data-post-url");
    if (postUrl) {
      // 带 data-post-url 的选择器：选中后立即提交
      window.htmx.ajax("POST", postUrl, { target: "#diary-day", swap: "outerHTML", values: { food_id: id } });
      return;
    }
    picker.dispatchEvent(new CustomEvent("picked", { bubbles: true }));
    showPortions(picker, button.getAttribute("data-portions"));
    var scope = picker.closest(".recipe-row") || picker.closest("form");
    var next = scope ? scope.querySelector("input[data-after-pick]") : null;
    if (next) { next.focus(); next.select(); }
  }

  document.addEventListener("click", function (evt) {
    var button = evt.target.closest ? evt.target.closest(".picker-results .pick") : null;
    if (button) { choose(button); return; }
    // 点到选择器外面：收起所有结果列表
    document.querySelectorAll(".food-picker").forEach(function (picker) {
      if (!picker.contains(evt.target)) closeResults(picker);
    });
  });

  // 手动改了搜索文字 = 之前选中的食物作废
  document.addEventListener("input", function (evt) {
    var el = evt.target;
    if (!el.classList || !el.classList.contains("picker-search")) return;
    var picker = el.closest(".food-picker");
    picker.querySelector(".picker-value").value = "";
    picker.querySelectorAll(".picker-aux").forEach(function (aux) { aux.value = ""; });
  });

  // 搜索框里按回车：选第一个结果，而不是提交整个表单
  document.addEventListener("keydown", function (evt) {
    var el = evt.target;
    if (!el.classList || !el.classList.contains("picker-search")) return;
    if (evt.key === "Enter") {
      evt.preventDefault();
      var first = el.closest(".food-picker").querySelector(".picker-results .pick");
      if (first) choose(first);
    } else if (evt.key === "Escape") {
      closeResults(el.closest(".food-picker"));
    }
  });

  // ---------- 快速录入：回车提交，Shift+回车换行 ----------
  document.addEventListener("keydown", function (evt) {
    var el = evt.target;
    if (!el.hasAttribute || !el.hasAttribute("data-enter-submit")) return;
    if (evt.key === "Enter" && !evt.shiftKey && !evt.isComposing) {
      evt.preventDefault();
      if (el.form && el.value.trim()) el.form.requestSubmit();
    }
  });

  // ---------- 菜谱原料行的增删 ----------
  document.addEventListener("click", function (evt) {
    if (!evt.target.closest) return;
    var add = evt.target.closest("[data-add-row]");
    if (add) {
      var template = document.getElementById(add.getAttribute("data-add-row"));
      var list = document.getElementById(add.getAttribute("data-row-list"));
      var row = template.content.firstElementChild.cloneNode(true);
      list.appendChild(row);
      window.htmx.process(row);
      row.querySelector(".picker-search").focus();
      return;
    }
    var remove = evt.target.closest("[data-remove-row]");
    if (remove) {
      var target = remove.closest(".recipe-row");
      var form = target.closest("form");
      target.remove();
      if (form) form.dispatchEvent(new CustomEvent("rows-changed"));
    }
  });

  // ---------- "采用建议"：<button data-fill-name="kcal" data-fill-value="1850"> 把值填进同一表单的输入框（不保存） ----------
  document.addEventListener("click", function (evt) {
    var button = evt.target.closest && evt.target.closest("[data-fill-name]");
    if (!button) return;
    var form = button.closest("form");
    var input = form && form.querySelector("[name='" + button.getAttribute("data-fill-name") + "']");
    if (!input) return;
    input.value = button.getAttribute("data-fill-value");
    input.dispatchEvent(new Event("change", { bubbles: true }));
    input.focus();
  });

  // ---------- 标签页切换：运动页「单项运动 | 训练日」、饮食页「快速录入 | 逐条添加」；记住添加方式 ----------
  var ADD_TAB_KEY = "fitlog.addTab";

  function getSavedAddTab() {
    try {
      var v = window.localStorage.getItem(ADD_TAB_KEY);
      if (v === "quick" || v === "one") return v;
    } catch (e) { /* 忽略 */ }
    return "";
  }

  function saveAddTab(mode) {
    if (mode !== "quick" && mode !== "one") return;
    try { window.localStorage.setItem(ADD_TAB_KEY, mode); } catch (e) { /* 忽略 */ }
  }

  function restoreSavedAddTab(force) {
    var card = document.getElementById("diary-add");
    if (!card) return;
    if (!force && card.hasAttribute("data-explicit-tab")) return;
    if (!force && document.getElementById("quick-confirm")) return;
    var saved = getSavedAddTab();
    if (saved) activateQuickTab(saved);
  }

  document.addEventListener("click", function (evt) {
    var tab = evt.target.closest && evt.target.closest("[data-quick-tab]");
    if (!tab) return;
    var card = tab.closest(".quick-add, [data-tabs]");
    var mode = tab.getAttribute("data-quick-tab");
    card.querySelectorAll("[data-quick-tab]").forEach(function (b) {
      b.setAttribute("aria-selected", b === tab ? "true" : "false");
    });
    card.querySelectorAll("[data-quick-panel]").forEach(function (p) {
      p.hidden = p.getAttribute("data-quick-panel") !== mode;
    });
    if (card.id === "diary-add") {
      card.removeAttribute("data-explicit-tab");
      saveAddTab(mode);
      // 切标签后，上一个标签留下的错误提示不再适用，清掉
      document.querySelectorAll(".md-sheet-err").forEach(function (el) { el.remove(); });
    }
    // 饮食页：切过去后把光标放到这一页的第一个输入框
    if (!card.hasAttribute("data-tabs")) return;
    var panel = card.querySelector("[data-quick-panel='" + mode + "']");
    var first = panel && panel.querySelector("textarea, input[type=search]");
    if (first) first.focus();
  });

  // 饮食页两个标签页各有一个隐藏的餐次字段（由抽屉标题里的餐次芯片决定），改一个另一个跟着变
  document.addEventListener("change", function (evt) {
    var sel = evt.target;
    if (!sel.hasAttribute || !sel.hasAttribute("data-meal-sync")) return;
    var sheet = getDiaryAddSheet();
    if (sheet) sheet.removeAttribute("data-meal-auto");
    var card = sel.closest("[data-tabs]");
    if (!card) return;
    card.querySelectorAll("[data-meal-sync]").forEach(function (s) {
      if (s !== sel) s.value = sel.value;
    });
  });

  function updateQuickDay(select) {
    var form = select.closest("form");
    var opt = select.options[select.selectedIndex];
    var hint = form.querySelector("[data-quick-day-hint]");
    var name = form.querySelector("[data-quick-day-name]");
    if (!opt || !hint) return;
    var workout = opt.getAttribute("data-workout-name");
    var minutes = opt.getAttribute("data-last-minutes");
    if (name) name.placeholder = "默认「" + workout + "」";
    hint.innerHTML = "";
    if (!minutes) { hint.textContent = "还没有填过总时长的「" + workout + "」；不填按估算。"; return; }
    hint.appendChild(document.createTextNode("上次「" + workout + "」（" + opt.getAttribute("data-last-date") + "）用时 " + (fmtDur(minutes) || (minutes + " 分钟")) + " "));
    var chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chip";
    chip.setAttribute("data-fill-name", "duration");
    chip.setAttribute("data-fill-value", minutes);
    chip.textContent = "填入 " + (fmtDur(minutes) || (minutes + " 分钟"));
    hint.appendChild(chip);
  }

  function initQuickDay() { document.querySelectorAll("select[data-quick-day]").forEach(updateQuickDay); }
  document.addEventListener("change", function (evt) {
    if (evt.target.matches && evt.target.matches("select[data-quick-day]")) updateQuickDay(evt.target);
  });
  document.addEventListener("htmx:afterSettle", initQuickDay);
  initQuickDay();

  // ---------- 图表卡片里的「每天 | 每周」切换（周期回顾 → 月回顾的运动消耗） ----------
  document.addEventListener("click", function (evt) {
    var button = evt.target.closest && evt.target.closest("[data-chart-view]");
    if (!button) return;
    var card = button.closest(".chart-card");
    var view = button.getAttribute("data-chart-view");
    card.querySelectorAll("[data-chart-view]").forEach(function (b) {
      b.setAttribute("aria-selected", b === button ? "true" : "false");
    });
    card.querySelectorAll("[data-chart-pane]").forEach(function (pane) {
      pane.hidden = pane.getAttribute("data-chart-pane") !== view;
    });
    // 隐藏时画的图尺寸是 0，显示出来后让 Chart.js 按新尺寸重画
    if (window.Chart) {
      card.querySelectorAll("[data-chart-pane]:not([hidden]) canvas").forEach(function (canvas) {
        var chart = window.Chart.getChart(canvas);
        if (chart) chart.resize();
      });
    }
  });

  // ---------- 文件夹标签页：本页分区（设置页），每个标签只显示对应的分区 ----------
  function localTabs() { return document.querySelector(".folder-tabs[data-local-tabs]"); }

  function showLocalTab(id, focus) {
    var nav = localTabs();
    if (!nav) return;
    var tabs = Array.prototype.slice.call(nav.querySelectorAll("a.folder-tab"));
    var ids = tabs.map(function (a) { return a.getAttribute("href").slice(1); });
    if (ids.indexOf(id) < 0) id = ids[0];
    var activeTab = null;
    tabs.forEach(function (a, i) {
      if (ids[i] === id) {
        a.setAttribute("aria-current", "page");
        activeTab = a;
      } else {
        a.removeAttribute("aria-current");
      }
      var section = document.getElementById(ids[i]);
      if (section) section.hidden = ids[i] !== id;
    });
    if (activeTab && nav.scrollWidth > nav.clientWidth && typeof activeTab.scrollIntoView === "function") {
      try { activeTab.scrollIntoView({ inline: "center", block: "nearest" }); } catch (e) { /* 忽略 */ }
    }
    if (focus) window.scrollTo(0, 0);
  }

  function currentLocalTab() {
    var nav = localTabs();
    var active = nav && nav.querySelector("a.folder-tab[aria-current]");
    return active ? active.getAttribute("href").slice(1) : "";
  }

  document.addEventListener("click", function (evt) {
    var tab = evt.target.closest && evt.target.closest(".folder-tabs[data-local-tabs] a.folder-tab");
    if (!tab) return;
    evt.preventDefault();
    var id = tab.getAttribute("href").slice(1);
    showLocalTab(id, false);
    try { history.replaceState(null, "", "#" + id); } catch (e) { /* 忽略 */ }
  });

  // 页内链接（如「去配置」指向 #settings-llm）也切换标签
  window.addEventListener("hashchange", function () { showLocalTab(location.hash.slice(1), true); });
  // 局部刷新换掉某个分区后，保持只显示当前标签
  document.addEventListener("htmx:afterSwap", function () { if (localTabs()) showLocalTab(currentLocalTab(), false); });
  if (localTabs()) showLocalTab(location.hash.slice(1), false);

  // ---------- 饮食记录：拖动 ⠿ 把一条记录移到另一餐 ----------
  var dragEntry = null;

  function clearDrop() {
    document.querySelectorAll("[data-drop-meal].drop-target").forEach(function (el) { el.classList.remove("drop-target"); });
  }

  document.addEventListener("dragstart", function (evt) {
    var handle = evt.target.closest && evt.target.closest(".drag-handle");
    if (!handle) return;
    dragEntry = handle.closest("[data-entry-id]");
    if (!dragEntry) return;
    evt.dataTransfer.effectAllowed = "move";
    evt.dataTransfer.setData("text/plain", dragEntry.getAttribute("data-entry-id"));
    try { evt.dataTransfer.setDragImage(dragEntry, 12, 12); } catch (e) { /* 旧浏览器 */ }
    dragEntry.classList.add("dragging");
  });

  document.addEventListener("dragover", function (evt) {
    if (!dragEntry) return;
    var card = evt.target.closest && evt.target.closest("[data-drop-meal]");
    if (!card || card.getAttribute("data-drop-meal") === dragEntry.getAttribute("data-entry-meal")) {
      clearDrop();
      return;
    }
    evt.preventDefault();
    evt.dataTransfer.dropEffect = "move";
    if (!card.classList.contains("drop-target")) { clearDrop(); card.classList.add("drop-target"); }
  });

  document.addEventListener("drop", function (evt) {
    if (!dragEntry) return;
    var card = evt.target.closest && evt.target.closest("[data-drop-meal]");
    var entry = dragEntry;
    clearDrop();
    if (!card || card.getAttribute("data-drop-meal") === entry.getAttribute("data-entry-meal")) return;
    evt.preventDefault();
    window.htmx.ajax("POST", "/diary/entries/" + entry.getAttribute("data-entry-id") + "/move", {
      target: "#diary-day", swap: "outerHTML", values: { meal: card.getAttribute("data-drop-meal") }
    });
  });

  document.addEventListener("dragend", function () {
    if (dragEntry) dragEntry.classList.remove("dragging");
    dragEntry = null;
    clearDrop();
  });

  // 每行操作的浮层（如运动页的「改时长」）：同一时间只开一个，点外面或按 Esc 关闭，里面有搜索框时聚焦它
  function closePops(except) {
    document.querySelectorAll("details.act-pop[open]").forEach(function (d) {
      if (d !== except) d.removeAttribute("open");
    });
  }
  document.addEventListener("toggle", function (evt) {
    var d = evt.target;
    if (!(d instanceof HTMLElement) || !d.matches("details.act-pop") || !d.open) return;
    closePops(d);
    var search = d.querySelector(".picker-search");
    if (search) search.focus();
  }, true);
  document.addEventListener("click", function (evt) {
    if (!evt.target.closest || (!evt.target.closest("details.act-pop") && !evt.target.closest(".date-pop"))) closePops(null);
  });
  document.addEventListener("keydown", function (evt) {
    if (evt.key === "Escape") closePops(null);
  });

  // ---------- AI 总结：生成计时、整区锁定与真停止 ----------
  var aiGen = null;

  // 本期备注框里按回车不提交表单，避免误触生成（输入法选词中不拦截）
  document.addEventListener("keydown", function (evt) {
    if (evt.key !== "Enter" || evt.isComposing) return;
    var el = evt.target;
    if (el && el.matches && el.matches("form[data-ai-generate] input[name='note']")) {
      evt.preventDefault();
    }
  });

  function makeJobId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "job-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
  }

  function aiElapsedText(startedAt) {
    var sec = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
    return "正在生成… 已用 " + sec + " 秒";
  }

  function resetAiGen() {
    if (!aiGen) return;
    clearInterval(aiGen.timer);
    var form = aiGen.form;
    var body = document.getElementById("ai-body");
    if (body) body.classList.remove("is-generating");
    if (form) {
      form.classList.remove("is-generating");
      var submit = form.querySelector("[data-ai-submit]");
      var stop = form.querySelector("[data-ai-stop]");
      var status = form.querySelector("[data-ai-status]");
      if (submit) submit.hidden = false;
      if (stop) stop.hidden = true;
      if (status) { status.hidden = true; status.textContent = ""; }
    }
    aiGen = null;
  }

  function currentAiTarget() {
    var targetEl = document.getElementById("ai-target");
    var body = document.getElementById("ai-body");
    var kind = (targetEl && targetEl.getAttribute("data-kind")) || (body && body.getAttribute("data-kind")) || "";
    var start = (targetEl && targetEl.getAttribute("data-start")) || (body && body.getAttribute("data-start")) || "";
    return { kind: kind, start: start };
  }

  document.addEventListener("htmx:configRequest", function (evt) {
    var el = evt.target;
    if (el && el.matches && el.matches("form[data-ai-generate]")) {
      if (aiGen) { evt.preventDefault(); return; }
      var job = makeJobId();
      var jobInput = el.querySelector("input[name='job']");
      if (jobInput) jobInput.value = job;
      evt.detail.parameters.job = job;
      return;
    }
    var path = evt.detail && evt.detail.path;
    if (path && (path.indexOf("/ai/body") === 0 || /^\/ai\/\d+\/delete$/.test(path))) {
      var inTarget = el && el.closest && el.closest("#ai-target");
      if (!inTarget) {
        var cur = currentAiTarget();
        if (cur.kind && cur.start) {
          evt.detail.parameters.kind = cur.kind;
          evt.detail.parameters.start = cur.start;
        }
      }
    }
  });

  document.addEventListener("htmx:beforeRequest", function (evt) {
    var form = evt.target;
    if (!form || !form.matches || !form.matches("form[data-ai-generate]")) return;
    if (aiGen) { evt.preventDefault(); return; }
    var jobInput = form.querySelector("input[name='job']");
    var job = jobInput ? jobInput.value : "";
    var body = document.getElementById("ai-body");
    var submit = form.querySelector("[data-ai-submit]");
    var stop = form.querySelector("[data-ai-stop]");
    var status = form.querySelector("[data-ai-status]");
    var startedAt = Date.now();
    if (body) body.classList.add("is-generating");
    form.classList.add("is-generating");
    if (submit) submit.hidden = true;
    if (stop) { stop.hidden = false; stop.focus(); }
    if (status) {
      status.textContent = aiElapsedText(startedAt);
      status.hidden = false;
    }
    aiGen = {
      form: form,
      job: job,
      startedAt: startedAt,
      timer: setInterval(function () {
        if (status) status.textContent = aiElapsedText(startedAt);
      }, 1000),
    };
  });

  function finishAiGen(evt) {
    var xhr = evt.detail && evt.detail.xhr;
    if (xhr && typeof xhr.getResponseHeader === "function") {
      var deletedTo = xhr.getResponseHeader("X-AI-Deleted-Redirect");
      if (deletedTo) {
        if (aiGen) resetAiGen();
        window.location.replace(deletedTo);
        return;
      }
      var createdId = xhr.getResponseHeader("X-AI-Created-Id");
      if (createdId && isMobileViewport() && document.body && document.body.classList.contains("page-ai-list")) {
        if (aiGen) resetAiGen();
        var bodyEl = document.getElementById("ai-body");
        var flt = (bodyEl && bodyEl.getAttribute("data-filter")) || "all";
        var dest = "/ai/r/" + encodeURIComponent(createdId) + (flt && flt !== "all" ? ("?filter=" + encodeURIComponent(flt)) : "");
        window.location.href = dest;
        return;
      }
    }
    if (!aiGen) return;
    var t = evt.target;
    if (t === aiGen.form || !aiGen.form.isConnected || (t && typeof t.contains === "function" && t.contains(aiGen.form))) {
      resetAiGen();
    }
  }
  document.addEventListener("htmx:afterRequest", finishAiGen);
  document.addEventListener("htmx:sendError", finishAiGen);
  document.addEventListener("htmx:timeout", finishAiGen);

  document.addEventListener("click", function (evt) {
    var btn = evt.target.closest && evt.target.closest("[data-ai-stop]");
    if (!btn || !aiGen) return;
    var current = aiGen;
    var body = document.getElementById("ai-body");
    var filter = (body && body.getAttribute("data-filter")) || "all";
    var selectedId = (body && body.getAttribute("data-selected-id")) || "";
    var viewMode = (body && body.getAttribute("data-view")) || "list";
    var cur = currentAiTarget();
    if (current.job) {
      fetch("/ai/cancel", {
        method: "POST",
        body: new URLSearchParams({ job: current.job }),
      }).catch(function () { /* 忽略网络异常 */ });
    }
    window.htmx.trigger(current.form, "htmx:abort");
    resetAiGen();
    var qs = new URLSearchParams({ filter: filter, stopped: "1", view: viewMode });
    if (selectedId) qs.set("id", selectedId);
    if (cur.kind && cur.start) { qs.set("kind", cur.kind); qs.set("start", cur.start); }
    window.htmx.ajax("GET", "/ai/body?" + qs.toString(), { target: "#ai-body", swap: "outerHTML" });
  });

  // ---------- AI 总结手机端：列表跳全文页、保留筛选与滚动位置、全文小节目录 ----------
  var AI_LIST_STATE_KEY = "fitlog:ai-list-state";

  function saveAiListState() {
    var body = document.getElementById("ai-body");
    var flt = (body && body.getAttribute("data-filter")) || "all";
    try {
      window.sessionStorage.setItem(AI_LIST_STATE_KEY, JSON.stringify({
        filter: flt,
        scrollY: Math.round(window.scrollY || window.pageYOffset || 0),
        ts: Date.now(),
      }));
    } catch (e) { /* 忽略存储异常 */ }
  }

  function restoreAiListScroll() {
    if (!isMobileViewport() || !document.body || !document.body.classList.contains("page-ai-list")) return;
    var raw = "";
    try { raw = window.sessionStorage.getItem(AI_LIST_STATE_KEY) || ""; } catch (e) { return; }
    if (!raw) return;
    try {
      var st = JSON.parse(raw);
      if (!st || (Date.now() - (st.ts || 0)) > 1800000) return;
      var body = document.getElementById("ai-body");
      var curFilter = (body && body.getAttribute("data-filter")) || "all";
      if (st.filter && st.filter !== curFilter) return;
      var y = Number(st.scrollY || 0);
      if (y > 0) {
        window.requestAnimationFrame(function () { window.scrollTo(0, y); });
      }
      window.sessionStorage.removeItem(AI_LIST_STATE_KEY);
    } catch (e) { /* 忽略解析错误 */ }
  }

  // 手机端老链接 /ai?id=123 自动转到全文页，避免落在看不到全文的列表页
  (function () {
    if (!isMobileViewport() || !document.body || !document.body.classList.contains("page-ai-list")) return;
    try {
      var sp = new URLSearchParams(window.location.search || "");
      var reqId = sp.get("id");
      if (reqId && /^\d+$/.test(reqId)) {
        var body = document.getElementById("ai-body");
        var selId = body && body.getAttribute("data-selected-id");
        if (selId === reqId) {
          var flt = sp.get("filter") || (body && body.getAttribute("data-filter")) || "all";
          window.location.replace("/ai/r/" + reqId + (flt && flt !== "all" ? ("?filter=" + encodeURIComponent(flt)) : ""));
          return;
        }
      }
    } catch (e) { /* 忽略 */ }
    restoreAiListScroll();
  })();

  window.addEventListener("pageshow", function () { restoreAiListScroll(); });

  // 手机端点击列表项或「查看」：放行原生整页跳转到 /ai/r/{id}，不走 HTMX 局部刷新
  document.addEventListener("click", function (evt) {
    if (!isMobileViewport() || evt.button !== 0 || evt.metaKey || evt.ctrlKey || evt.shiftKey || evt.altKey) return;
    if (!document.body || !document.body.classList.contains("page-ai-list")) return;
    var link = evt.target && evt.target.closest && evt.target.closest("a.ai-item, a.ai-view-link");
    if (!link) return;
    var href = link.getAttribute("href") || "";
    if (href.indexOf("/ai/r/") !== 0) return;
    saveAiListState();
    evt.stopImmediatePropagation();
  }, true);

  // 手机端列表页切换筛选胶囊后，把 filter 同步到地址栏，便于按返回键时恢复筛选
  document.addEventListener("htmx:afterSettle", function () {
    if (!isMobileViewport() || !document.body || !document.body.classList.contains("page-ai-list")) return;
    var bodyEl = document.getElementById("ai-body");
    if (!bodyEl) return;
    var flt = bodyEl.getAttribute("data-filter") || "all";
    try {
      var u = new URL(window.location.href);
      if (u.pathname === "/ai") {
        if (flt && flt !== "all") u.searchParams.set("filter", flt);
        else u.searchParams.delete("filter");
        u.searchParams.delete("deleted");
        var next = u.pathname + u.search + u.hash;
        if (next !== window.location.pathname + window.location.search + window.location.hash) {
          window.history.replaceState(null, "", next);
        }
      }
    } catch (e) { /* 忽略 */ }
  });

  function initAiToc() {
    var toc = document.querySelector(".ai-detail [data-ai-toc]");
    var md = document.querySelector(".ai-detail .markdown");
    if (!toc || !md) return;
    var headings = Array.prototype.slice.call(md.querySelectorAll("h2, h3"));
    toc.innerHTML = "";
    if (headings.length <= 2) {
      toc.hidden = true;
      return;
    }
    headings.forEach(function (h, idx) {
      var id = h.id || ("ai-sec-" + (idx + 1));
      h.id = id;
      var a = document.createElement("a");
      a.className = "ai-toc-pill";
      a.href = "#" + id;
      a.setAttribute("data-smooth-scroll", "");
      a.textContent = (h.textContent || "").trim();
      toc.appendChild(a);
    });
    toc.hidden = false;
  }
  initAiToc();
  document.addEventListener("htmx:afterSettle", initAiToc);
  document.addEventListener("fitlog:main-swapped", initAiToc);

  // ---------- AI 批量分类预览：全选 / 全不选、下拉联动勾选、确认写入计数 ----------
  function syncCategorizeCount() {
    var form = document.getElementById("categorize-form");
    if (!form) return;
    var boxes = form.querySelectorAll("input[type=checkbox][name='ids']");
    var validChecked = 0;
    var checkedBoxes = 0;
    boxes.forEach(function (box) {
      if (!box.checked) return;
      checkedBoxes += 1;
      var sel = form.querySelector("select[name='cat_" + box.value + "']");
      if (sel && sel.value) validChecked += 1;
    });
    var master = form.querySelector("input[type=checkbox][data-check-all='ids']");
    if (master) master.checked = boxes.length > 0 && checkedBoxes === boxes.length;
    var count = form.querySelector("[data-cat-count]");
    if (count) count.textContent = String(validChecked);
    var submit = form.querySelector("[data-cat-submit]");
    if (submit) submit.disabled = validChecked === 0;
  }

  document.addEventListener("click", function (evt) {
    var btn = evt.target.closest && evt.target.closest("[data-cat-select]");
    if (!btn) return;
    var form = document.getElementById("categorize-form");
    if (!form) return;
    var check = btn.getAttribute("data-cat-select") === "all";
    form.querySelectorAll("input[type=checkbox][name='ids']").forEach(function (box) {
      box.checked = check;
    });
    syncCategorizeCount();
  });

  document.addEventListener("change", function (evt) {
    var form = document.getElementById("categorize-form");
    if (!form || !form.contains(evt.target)) return;
    if (evt.target.matches && evt.target.matches("select[name^='cat_']")) {
      var id = evt.target.name.slice(4);
      var box = form.querySelector("input[type=checkbox][name='ids'][value='" + id + "']");
      if (box) box.checked = Boolean(evt.target.value);
    }
    syncCategorizeCount();
  });

  document.addEventListener("htmx:afterSwap", syncCategorizeCount);
  syncCategorizeCount();

  // ---------- 运动概览：快速添加弹窗（原生 <dialog>；手机端接入返回键管理） ----------
  var quickModalCtrl = null;
  var pendingScrollExDetail = false;

  function showDialog(dlg) {
    if (!dlg || dlg.open) return;
    if (typeof dlg.showModal === "function") dlg.showModal();
    else dlg.setAttribute("open", "");
    initQuickDay();
  }

  function closeDialog(dlg) {
    if (!dlg || !dlg.open) return;
    if (typeof dlg.close === "function") dlg.close();
    else dlg.removeAttribute("open");
  }

  function syncQuickWorkoutLink(dlg, dateVal) {
    if (!dlg || !dateVal) return;
    dlg.querySelectorAll("[data-quick-workout-link]").forEach(function (a) {
      a.setAttribute("href", "/exercise/workout/new?date=" + encodeURIComponent(dateVal));
    });
  }

  function applyQuickModalDate(dlg, dateVal) {
    if (!dlg || !dateVal) return;
    dlg.querySelectorAll('input[name="date"]').forEach(function (inp) {
      inp.value = dateVal;
      inp.dispatchEvent(new Event("change", { bubbles: true }));
    });
    syncQuickWorkoutLink(dlg, dateVal);
  }

  function syncQuickModalMaxHeight() {
    var dlg = document.getElementById("quick-add-dialog");
    if (!dlg) return;
    var vv = window.visualViewport;
    var h = (vv && vv.height) ? vv.height : window.innerHeight;
    if (h > 0) {
      var pad = isMobileWidth() ? 12 : 48;
      dlg.style.setProperty("--quick-modal-max-h", Math.max(240, Math.floor(h - pad)) + "px");
    }
  }

  function openQuickModal(shouldPush, targetDate) {
    var dlg = document.getElementById("quick-add-dialog");
    if (!dlg) return;
    if (targetDate) {
      applyQuickModalDate(dlg, targetDate);
    } else {
      var firstDate = dlg.querySelector('input[name="date"]');
      if (firstDate && firstDate.value) syncQuickWorkoutLink(dlg, firstDate.value);
    }
    syncQuickModalMaxHeight();
    initExqForms(dlg);
    if (quickModalCtrl && isMobileWidth()) {
      quickModalCtrl.open(shouldPush !== false);
    } else {
      showDialog(dlg);
    }
  }

  function closeQuickModal() {
    var dlg = document.getElementById("quick-add-dialog");
    if (quickModalCtrl && (quickModalCtrl.isOpen() || quickModalCtrl.isPushed())) {
      quickModalCtrl.close(false);
    } else {
      closeDialog(dlg);
    }
  }

  // data-open 是服务端给「这一次渲染」的一次性标记：自动打开后立刻摘掉，
  // 并记住已处理过的 dialog 节点，之后任何局部刷新（周卡切换、删除撤销等）都不会再把它打开。
  var autoOpenedDialogs = typeof WeakSet === "function" ? new WeakSet() : null;

  function openAutoDialogs() {
    var dlg = document.querySelector("dialog.quick-modal[data-open]");
    if (!dlg) return;
    dlg.removeAttribute("data-open");
    if (autoOpenedDialogs) {
      if (autoOpenedDialogs.has(dlg)) return;
      autoOpenedDialogs.add(dlg);
    }
    if (dlg.id === "quick-add-dialog") {
      try {
        var params = new URLSearchParams(window.location.search);
        if (params.has("quick")) {
          params.delete("quick");
          var qs = params.toString();
          var clean = window.location.pathname + (qs ? "?" + qs : "") + window.location.hash;
          window.history.replaceState(null, "", clean);
        }
      } catch (e) { /* 忽略 */ }
      openQuickModal(!(quickModalCtrl && quickModalCtrl.isPushed()));
    } else {
      showDialog(dlg);
    }
  }

  function scrollToExDayDetail() {
    var el = document.getElementById("exercise-day-detail");
    if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  document.addEventListener("click", function (evt) {
    var trendTab = evt.target.closest && evt.target.closest("[data-mx-trend-tab]");
    if (trendTab) {
      var card = trendTab.closest(".mx-trend");
      var key = trendTab.getAttribute("data-mx-trend-tab");
      if (!card || !key) return;
      card.querySelectorAll("[data-mx-trend-tab]").forEach(function (b) {
        var on = b === trendTab;
        b.classList.toggle("is-on", on);
        b.setAttribute("aria-selected", on ? "true" : "false");
      });
      card.querySelectorAll("[data-mx-trend-pane]").forEach(function (p) {
        p.hidden = p.getAttribute("data-mx-trend-pane") !== key;
      });
      return;
    }
    var scrollRow = evt.target.closest && evt.target.closest("[data-mx-scroll-detail]");
    if (scrollRow) {
      if (scrollRow.hasAttribute("hx-get")) {
        pendingScrollExDetail = true;
      } else {
        evt.preventDefault();
        scrollToExDayDetail();
      }
      return;
    }
    var openBtn = evt.target.closest && evt.target.closest("[data-open-quick-modal]");
    if (openBtn) {
      openQuickModal(true, openBtn.getAttribute("data-quick-date") || "");
      return;
    }
    var closeBtn = evt.target.closest && evt.target.closest("[data-close-quick-modal]");
    if (closeBtn) {
      var targetDlg = closeBtn.closest("dialog");
      if (targetDlg && targetDlg.id === "quick-add-dialog") closeQuickModal();
      else closeDialog(targetDlg);
      return;
    }
    if (evt.target && evt.target.matches && evt.target.matches("dialog.quick-modal")) {
      if (evt.target.id === "quick-add-dialog") closeQuickModal();
      else closeDialog(evt.target);
      return;
    }
    var quickLink = evt.target.closest && evt.target.closest("#quick-add-dialog a[href]");
    if (quickLink && quickModalCtrl && quickModalCtrl.isOpen()) {
      quickModalCtrl.navigateOut(quickLink.getAttribute("href"), evt);
    }
  });

  document.addEventListener("change", function (evt) {
    var t = evt.target;
    if (!t || t.name !== "date" || !t.closest) return;
    var dlg = t.closest("#quick-add-dialog");
    if (dlg && t.value) syncQuickWorkoutLink(dlg, t.value);
  });

  document.addEventListener("cancel", function (evt) {
    var t = evt.target;
    if (t && t.id === "quick-add-dialog" && quickModalCtrl && quickModalCtrl.isPushed()) {
      evt.preventDefault();
      quickModalCtrl.close(false);
    }
  }, true);

  document.addEventListener("htmx:afterSettle", function () {
    var dlg = document.getElementById("quick-add-dialog");
    if (dlg && dlg.hasAttribute("data-open")) {
      openAutoDialogs();
    } else if (quickModalCtrl && quickModalCtrl.isPushed() && (!dlg || !dlg.open)) {
      quickModalCtrl.close(false);
    }
    if (pendingScrollExDetail) {
      pendingScrollExDetail = false;
      scrollToExDayDetail();
    }
  });

  // ---------- 训练日：按住 ⠿ 拖动排序 + 聚焦把手后 ← → 键移动 ----------
  var dragDayCard = null;
  var dragDayGrid = null;
  var dragDayBefore = null;
  var dayPlaceholder = null;
  var dragDayFrame = null;

  function dayIdsIn(grid) {
    return Array.prototype.slice.call(grid.querySelectorAll(":scope > .day-card[data-day-id]"))
      .map(function (el) { return el.getAttribute("data-day-id"); });
  }

  function submitDayOrder(ids) {
    var params = new URLSearchParams();
    ids.forEach(function (id) { params.append("ids", id); });
    fetch("/exercise/days/reorder", {
      method: "POST",
      body: params,
      headers: { "X-Requested-With": "fetch" },
      credentials: "same-origin",
    }).then(function (resp) {
      if (!resp.ok) showToast("调整顺序失败，正在刷新列表。");
      window.location.reload();
    }).catch(function () {
      showToast("无法连接服务器，请稍后重试。");
      window.location.reload();
    });
  }

  function cleanupDayDrag() {
    if (dragDayFrame) { cancelAnimationFrame(dragDayFrame); dragDayFrame = null; }
    if (dayPlaceholder && dayPlaceholder.parentNode) dayPlaceholder.parentNode.removeChild(dayPlaceholder);
    if (dragDayCard) {
      dragDayCard.classList.remove("is-dragging-origin");
      dragDayCard.classList.remove("is-drag-hidden");
    }
    dragDayCard = null;
    dragDayGrid = null;
    dragDayBefore = null;
    dayPlaceholder = null;
  }

  document.addEventListener("dragstart", function (evt) {
    var handle = evt.target.closest && evt.target.closest("[data-day-drag]");
    if (!handle) return;
    var card = handle.closest(".day-card[data-day-id]");
    var grid = card && card.closest("[data-day-cards]");
    if (!card || !grid) return;
    dragDayCard = card;
    dragDayGrid = grid;
    dragDayBefore = dayIdsIn(grid).join(",");
    dayPlaceholder = document.createElement("div");
    dayPlaceholder.className = "day-card-placeholder";
    dayPlaceholder.setAttribute("aria-label", "目标放置位置");
    dayPlaceholder.style.minHeight = Math.max(240, card.offsetHeight) + "px";
    dayPlaceholder.innerHTML = '<span class="placeholder-pill">↓ 松开放到此处</span>';
    evt.dataTransfer.effectAllowed = "move";
    evt.dataTransfer.setData("text/plain", card.getAttribute("data-day-id"));
    try {
      evt.dataTransfer.setDragImage(card, Math.max(16, card.offsetWidth - 28), 24);
    } catch (e) { /* 旧浏览器 */ }
    card.classList.add("is-dragging-origin");
    dragDayFrame = requestAnimationFrame(function () {
      dragDayFrame = null;
      if (!dragDayCard || !dragDayGrid || !dayPlaceholder) return;
      dragDayGrid.insertBefore(dayPlaceholder, dragDayCard.nextSibling);
      dragDayCard.classList.add("is-drag-hidden");
    });
  });

  document.addEventListener("dragover", function (evt) {
    if (!dragDayCard || !dragDayGrid || !dayPlaceholder) return;
    var grid = evt.target.closest && evt.target.closest("[data-day-cards]");
    if (grid !== dragDayGrid) return;
    evt.preventDefault();
    evt.dataTransfer.dropEffect = "move";
    var target = evt.target.closest && evt.target.closest(".day-card[data-day-id]");
    if (!target || target === dragDayCard || target.parentNode !== dragDayGrid) return;
    var rect = target.getBoundingClientRect();
    var cols = window.getComputedStyle(dragDayGrid).gridTemplateColumns.trim().split(/\s+/).length;
    var before = cols > 1
      ? (evt.clientX < rect.left + rect.width / 2)
      : (evt.clientY < rect.top + rect.height / 2);
    if (before) {
      if (target.previousSibling !== dayPlaceholder) dragDayGrid.insertBefore(dayPlaceholder, target);
    } else {
      if (target.nextSibling !== dayPlaceholder) dragDayGrid.insertBefore(dayPlaceholder, target.nextSibling);
    }
  });

  document.addEventListener("drop", function (evt) {
    if (!dragDayCard || !dragDayGrid) return;
    var grid = evt.target.closest && evt.target.closest("[data-day-cards]");
    if (grid !== dragDayGrid) return;
    evt.preventDefault();
    var card = dragDayCard;
    var before = dragDayBefore;
    if (dayPlaceholder && dayPlaceholder.parentNode === grid) {
      grid.insertBefore(card, dayPlaceholder);
    }
    cleanupDayDrag();
    var afterIds = dayIdsIn(grid);
    if (afterIds.join(",") !== before) submitDayOrder(afterIds);
  });

  document.addEventListener("dragend", function () {
    if (dragDayCard) cleanupDayDrag();
  });

  document.addEventListener("keydown", function (evt) {
    var handle = evt.target;
    if (!handle || !handle.matches || !handle.matches("[data-day-drag]")) return;
    var offset = 0;
    if (evt.key === "ArrowLeft" || evt.key === "ArrowUp") offset = -1;
    else if (evt.key === "ArrowRight" || evt.key === "ArrowDown") offset = 1;
    else return;
    var card = handle.closest(".day-card[data-day-id]");
    var grid = card && card.closest("[data-day-cards]");
    if (!card || !grid) return;
    var ids = dayIdsIn(grid);
    var id = card.getAttribute("data-day-id");
    var idx = ids.indexOf(id);
    var next = idx + offset;
    if (idx < 0 || next < 0 || next >= ids.length) return;
    evt.preventDefault();
    var tmp = ids[idx];
    ids[idx] = ids[next];
    ids[next] = tmp;
    submitDayOrder(ids);
  });

  // ---------- 计划页月历：点历史格子弹出单日补填小卡片 ----------
  var dayPopAnchor = null;
  var dayPopDate = "";

  function getDayPop() { return document.getElementById("plans-day-pop"); }

  function clearDayOpenMark() {
    document.querySelectorAll("#plans-cal .c.is-open").forEach(function (el) {
      el.classList.remove("is-open");
    });
  }

  function resolveDayAnchor() {
    if (dayPopAnchor && dayPopAnchor.isConnected) return dayPopAnchor;
    if (!dayPopDate) return null;
    dayPopAnchor = document.querySelector('#plans-cal [data-plan-day-trigger][data-day="' + dayPopDate + '"]');
    return dayPopAnchor;
  }

  function placeDayPop() {
    var pop = getDayPop();
    if (!pop || pop.hidden) return;
    var anchor = resolveDayAnchor();
    if (!anchor) return;
    clearDayOpenMark();
    anchor.classList.add("is-open");
    var rect = anchor.getBoundingClientRect();
    var width = pop.offsetWidth;
    var height = pop.offsetHeight;
    var sx = window.scrollX;
    var sy = window.scrollY;
    var clientW = document.documentElement.clientWidth;
    var left = rect.left + sx + rect.width / 2 - width / 2;
    left = Math.max(8 + sx, Math.min(left, sx + clientW - width - 8));
    var top = rect.bottom + sy + 8;
    if (rect.bottom + height + 16 > window.innerHeight && rect.top > height + 16) {
      top = rect.top + sy - height - 8;
    }
    pop.style.left = left + "px";
    pop.style.top = top + "px";
  }

  function closeDayPop(refocus) {
    var pop = getDayPop();
    if (!pop || pop.hidden) return;
    var anchor = resolveDayAnchor();
    pop.hidden = true;
    pop.innerHTML = "";
    clearDayOpenMark();
    dayPopAnchor = null;
    dayPopDate = "";
    if (refocus && anchor && anchor.isConnected) anchor.focus();
  }

  document.addEventListener("click", function (evt) {
    var trigger = evt.target.closest ? evt.target.closest("[data-plan-day-trigger]") : null;
    if (trigger) {
      dayPopAnchor = trigger;
      dayPopDate = trigger.getAttribute("data-day") || "";
      clearDayOpenMark();
      trigger.classList.add("is-open");
      return;
    }
    var closeBtn = evt.target.closest ? evt.target.closest("[data-plan-day-close]") : null;
    if (closeBtn) { closeDayPop(true); return; }
    var calSwitch = evt.target.closest ? evt.target.closest(".plans-cal-tab, .plans-cal-nav a") : null;
    if (calSwitch) { closeDayPop(false); return; }
    var pop = getDayPop();
    if (pop && !pop.hidden && evt.target.isConnected && !pop.contains(evt.target)) {
      closeDayPop(false);
    }
  });

  document.addEventListener("keydown", function (evt) {
    if (evt.key !== "Escape") return;
    var pop = getDayPop();
    if (pop && !pop.hidden) {
      evt.preventDefault();
      closeDayPop(true);
    }
  });

  document.addEventListener("htmx:afterSwap", function (evt) {
    var target = evt.detail && evt.detail.target;
    if (!target || target.id !== "plans-day-pop") return;
    var card = target.querySelector("[data-plan-day-card]");
    if (!card) { closeDayPop(false); return; }
    dayPopDate = card.getAttribute("data-day") || dayPopDate;
    if (target.parentNode !== document.body) document.body.appendChild(target);
    target.hidden = false;
    placeDayPop();
  });

  document.addEventListener("htmx:afterSettle", function () {
    var pop = getDayPop();
    if (pop && !pop.hidden && dayPopDate) placeDayPop();
  });

  window.addEventListener("resize", function () { placeDayPop(); });

  // ---------- 快捷添加的「撤销」操作（供直接弹出与刷新后恢复共用） ----------
  function undoAddedEntry(entryId, btn) {
    if (!entryId) return;
    if (btn) btn.disabled = true;
    clearTimeout(toastTimer);
    fetch("/diary/entries/" + encodeURIComponent(String(entryId)) + "/delete", {
      method: "POST",
      credentials: "same-origin",
    }).then(function (resp) {
      if (resp.status === 404) {
        showToast("该记录已删除。", { tone: "info" });
        return;
      }
      if (!resp.ok) throw new Error("http " + resp.status);
      if (forgetMultiEntry(entryId)) {
        showToast("已撤销", { tone: "info" });
        return;
      }
      var cur = normPathname(window.location.pathname);
      if (cur === "/" || cur === "/diary") {
        queueToast({ message: "已撤销", tone: "info" });
        window.location.reload();
        return;
      }
      showToast("已撤销", { tone: "info" });
    }).catch(function () {
      showToast("撤销失败，请稍后重试。");
    });
  }

  function showUndoAddToast(message, entryId) {
    if (!entryId) {
      showToast(message, { tone: "info" });
      return;
    }
    showToast(message, {
      tone: "info",
      duration: 5000,
      actionLabel: "撤销",
      onAction: function (btn) { undoAddedEntry(entryId, btn); },
    });
  }

  // ---------- 快捷喝水的「撤销」（任务 055）：POST /water add=-N 同一天；首页 / 饮食页撤销后刷新饮水显示 ----------
  function applyDiaryWaterHtml(html, date) {
    var box = document.getElementById("diary-water");
    var diaryEl = document.getElementById("diary-day");
    var pageDate = diaryEl ? (diaryEl.getAttribute("data-ctx-date") || "") : "";
    if (!box || pageDate !== date) return;
    box.outerHTML = html;
    var fresh = document.getElementById("diary-water");
    if (fresh && window.htmx) window.htmx.process(fresh);
  }

  function undoWater(amount, date, btn) {
    if (!amount || !date) return;
    if (btn) btn.disabled = true;
    clearTimeout(toastTimer);
    fetch("/water", {
      method: "POST",
      body: new URLSearchParams({ add: String(-amount), date: date }),
      credentials: "same-origin",
    }).then(function (resp) {
      if (!resp.ok) throw new Error("http " + resp.status);
      return resp.text();
    }).then(function (html) {
      var cur = normPathname(window.location.pathname);
      if (cur === "/") {
        queueToast({ message: "已撤销", tone: "info" });
        window.location.reload();
        return;
      }
      if (cur === "/diary") applyDiaryWaterHtml(html, date);
      showToast("已撤销", { tone: "info" });
    }).catch(function () {
      showToast("撤销失败，请稍后重试。");
    });
  }

  function showWaterUndoToast(message, amount, date) {
    showToast(message, {
      tone: "info",
      duration: 6000,
      actionLabel: "撤销",
      onAction: function (btn) { undoWater(amount, date, btn); },
    });
  }

  // ---------- 刷新后待显示的 toast（如手机「＋」抽屉记水 / 常用收藏添加与撤销后刷新页面） ----------
  try {
    var pendingRaw = window.sessionStorage.getItem("fitlog_toast");
    if (pendingRaw) {
      window.sessionStorage.removeItem("fitlog_toast");
      var parsed = null;
      try { parsed = JSON.parse(pendingRaw); } catch (e) { parsed = null; }
      if (parsed && typeof parsed === "object" && parsed.message) {
        if (parsed.undoEntryId) showUndoAddToast(parsed.message, parsed.undoEntryId);
        else if (parsed.undoWater && parsed.undoWater.amount && parsed.undoWater.date) {
          showWaterUndoToast(parsed.message, parsed.undoWater.amount, parsed.undoWater.date);
        }
        else showToast(parsed.message, { tone: parsed.tone || "info" });
      } else {
        showToast(pendingRaw, { tone: "info" });
      }
    }
  } catch (e) { /* 忽略隐私模式限制 */ }

  // ---------- 共用底部抽屉管理（遮罩 + 返回键 / ESC 关闭 + 历史记录不残留） ----------
  var bottomSheets = [];
  var multiBackPending = null;
  var bottomSheetOpenSeq = 0;

  function isMobileWidth() {
    return Boolean(window.matchMedia && window.matchMedia("(max-width: 640px)").matches);
  }

  function createBottomSheet(opts) {
    var pushed = false;
    var closingHistory = false;
    var afterBack = null;

    var api = {
      name: opts.name,
      _openSeq: 0,
      isOpen: opts.isOpen,
      isPushed: function () { return pushed; },
      open: function (shouldPush) {
        api._openSeq = ++bottomSheetOpenSeq;
        var inheritedPush = false;
        if (!opts.nested) {
          bottomSheets.forEach(function (other) {
            if (other !== api && (other.isOpen() || other.isPushed())) {
              if (other.isPushed()) inheritedPush = true;
              other._silentlyReset();
            }
          });
        }
        opts.showDom();
        if (inheritedPush) {
          pushed = true;
        } else if (shouldPush !== false && !pushed) {
          try {
            window.history.pushState({ bottomSheet: opts.name }, "");
            pushed = true;
          } catch (e) { pushed = false; }
        }
      },
      close: function (fromPopState, onDone) {
        var wasOpen = opts.isOpen();
        opts.hideDom();
        if (!fromPopState && pushed) {
          pushed = false;
          closingHistory = true;
          afterBack = typeof onDone === "function" ? onDone : null;
          try {
            window.history.back();
          } catch (e) {
            closingHistory = false;
            var fn = afterBack;
            afterBack = null;
            if (fn) fn();
          }
        } else {
          pushed = false;
          if (typeof onDone === "function") onDone();
        }
        return wasOpen;
      },
      navigateOut: function (href, evt) {
        // 从抽屉跳页：用 location.replace 覆盖抽屉压入的那条 history，保证新页按一次返回即离开
        if (href && pushed && !evt.metaKey && !evt.ctrlKey && !evt.shiftKey && !evt.altKey && evt.button === 0) {
          evt.preventDefault();
          pushed = false;
          opts.hideDom();
          window.location.replace(href);
          return true;
        }
        pushed = false;
        opts.hideDom();
        return false;
      },
      _silentlyReset: function () {
        pushed = false;
        closingHistory = false;
        afterBack = null;
        opts.hideDom();
      },
      _handlePopState: function () {
        if (closingHistory) {
          closingHistory = false;
          var fn = afterBack;
          afterBack = null;
          if (fn) fn();
          return true;
        }
        return false;
      },
    };
    bottomSheets.push(api);
    return api;
  }

  function topOpenSheet() {
    var top = null;
    var topSeq = -1;
    for (var i = 0; i < bottomSheets.length; i++) {
      var sheet = bottomSheets[i];
      if (!sheet.isOpen()) continue;
      var seq = sheet._openSeq || 0;
      if (seq >= topSeq) {
        topSeq = seq;
        top = sheet;
      }
    }
    return top;
  }

  function closeBottomSheets(sheets, onDone) {
    var steps = 0;
    sheets.forEach(function (ctrl) {
      if (ctrl.isPushed()) steps += 1;
      ctrl._silentlyReset();
    });
    if (steps > 0) {
      multiBackPending = typeof onDone === "function" ? onDone : function () {};
      try {
        window.history.go(-steps);
      } catch (e) {
        var fn = multiBackPending;
        multiBackPending = null;
        if (fn) fn();
      }
    } else if (typeof onDone === "function") {
      onDone();
    }
  }

  // ---------- 手机「＋」抽屉：打开/关闭、安卓返回键关闭、+300ml、常用/收藏分段与填克数小抽屉 ----------
  var plusSheet = document.getElementById("plus-sheet");
  var plusScrim = document.getElementById("plus-scrim");
  var plusQtySheet = document.getElementById("plus-qty-sheet");
  var plusQtyScrim = document.getElementById("plus-qty-scrim");
  var plusBusy = false;
  var PLUS_TAB_KEY = "fitlog_plus_tab";

  function getSavedPlusTab() {
    try {
      var saved = window.localStorage.getItem(PLUS_TAB_KEY);
      if (saved === "favorite" || saved === "frequent") return saved;
    } catch (e) { /* 忽略 */ }
    return "frequent";
  }

  function savePlusTab(kind) {
    try { window.localStorage.setItem(PLUS_TAB_KEY, kind); } catch (e) { /* 忽略 */ }
  }

  function setPlusTabUI(kind) {
    if (!plusSheet) return;
    plusSheet.querySelectorAll("[data-plus-tab]").forEach(function (btn) {
      var on = btn.getAttribute("data-plus-tab") === kind;
      btn.classList.toggle("is-on", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  function setPlusExpanded(open) {
    document.querySelectorAll("[data-plus-toggle]").forEach(function (btn) {
      btn.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  var plusCtrl = createBottomSheet({
    name: "plus",
    isOpen: function () { return Boolean(plusSheet && !plusSheet.hidden); },
    showDom: function () {
      if (!plusSheet || !plusScrim) return;
      plusScrim.hidden = false;
      plusSheet.hidden = false;
      document.body.classList.add("plus-sheet-open");
      setPlusExpanded(true);
    },
    hideDom: function () {
      if (!plusSheet || !plusScrim) return;
      plusScrim.hidden = true;
      plusSheet.hidden = true;
      document.body.classList.remove("plus-sheet-open");
      setPlusExpanded(false);
      onMultiSheetClosed("plus");
    },
  });

  function syncPlusQtyMaxHeight() {
    if (!plusQtySheet) return;
    var vv = window.visualViewport;
    var h = (vv && vv.height) ? vv.height : window.innerHeight;
    if (h > 0) {
      plusQtySheet.style.setProperty("--qty-sheet-max-h", Math.max(240, Math.floor(h - 12)) + "px");
    }
  }

  var plusQtyCtrl = createBottomSheet({
    name: "plus-qty",
    nested: true,
    isOpen: function () { return Boolean(plusQtySheet && !plusQtySheet.hidden); },
    showDom: function () {
      if (!plusQtySheet || !plusQtyScrim) return;
      plusQtyScrim.hidden = false;
      plusQtySheet.hidden = false;
      plusQtySheet.style.transform = "";
      plusQtySheet.style.transition = "";
      syncPlusQtyMaxHeight();
      document.body.classList.add("plus-qty-open");
    },
    hideDom: function () {
      if (!plusQtySheet || !plusQtyScrim) return;
      plusQtyScrim.hidden = true;
      plusQtySheet.hidden = true;
      plusQtySheet.style.transform = "";
      plusQtySheet.style.transition = "";
      document.body.classList.remove("plus-qty-open");
    },
  });

  function formatPqtyNum(val) {
    if (!isFinite(val)) return "0";
    var rounded = Math.round(val * 10) / 10;
    return String(rounded);
  }

  function parsePqtyGrams(raw) {
    var s = String(raw == null ? "" : raw).trim().replace(/，/g, ".").replace(/。/g, ".");
    if (!s) return NaN;
    var n = Number(s);
    return isFinite(n) ? n : NaN;
  }

  function updatePlusQtyPreview() {
    if (!plusQtySheet) return;
    var root = plusQtySheet.querySelector("[data-pqty-root]");
    if (!root) return;
    var input = root.querySelector("[data-pqty-grams]");
    var g = parsePqtyGrams(input ? input.value : "");
    var valid = isFinite(g) && g > 0;
    var factor = valid ? (g / 100) : 0;
    var k100 = Number(root.getAttribute("data-kcal-100") || "0");
    var p100 = Number(root.getAttribute("data-protein-100") || "0");
    var f100 = Number(root.getAttribute("data-fat-100") || "0");
    var c100 = Number(root.getAttribute("data-carbs-100") || "0");
    var kEl = root.querySelector("[data-pqty-kcal]");
    var pEl = root.querySelector("[data-pqty-protein]");
    var fEl = root.querySelector("[data-pqty-fat]");
    var cEl = root.querySelector("[data-pqty-carbs]");
    if (kEl) kEl.textContent = valid ? String(Math.round(k100 * factor)) : "0";
    if (pEl) pEl.textContent = valid ? formatPqtyNum(p100 * factor) : "0";
    if (fEl) fEl.textContent = valid ? formatPqtyNum(f100 * factor) : "0";
    if (cEl) cEl.textContent = valid ? formatPqtyNum(c100 * factor) : "0";
    root.querySelectorAll("[data-pqty-chip]").forEach(function (chip) {
      var cg = Number(chip.getAttribute("data-pqty-chip"));
      chip.classList.toggle("is-on", valid && isFinite(cg) && Math.abs(g - cg) < 0.05);
    });
  }

  var plusTargetDate = "";

  function syncPlusTargetDateUI() {
    if (!plusSheet) return;
    var today = getAppToday();
    var target = plusTargetDate || today;
    var isPast = target !== today;
    var ctxBar = plusSheet.querySelector("[data-plus-ctx-bar]");
    var ctxLabel = plusSheet.querySelector("[data-plus-ctx-label]");
    if (ctxBar) ctxBar.hidden = !isPast;
    if (ctxLabel && isPast) ctxLabel.textContent = "记到 " + formatShortDateWeekday(target);

    var defaultMeal = currentDefaultMeal();
    var mealLabels = readMealLabels();
    plusSheet.querySelectorAll("[data-plus-kind]").forEach(function (link) {
      var kind = link.getAttribute("data-plus-kind");
      if (kind === "diary") {
        link.setAttribute("data-default-meal", defaultMeal);
        var hintEl = link.querySelector(".plus-meal-hint");
        if (hintEl && mealLabels[defaultMeal]) hintEl.textContent = "→ " + mealLabels[defaultMeal];
        var url = "/diary?add=" + encodeURIComponent(defaultMeal);
        if (isPast) url += "&date=" + encodeURIComponent(target);
        link.setAttribute("href", url);
      } else if (kind === "weight") {
        link.setAttribute("href", "/weight?focus=weight" + (isPast ? "&day=" + encodeURIComponent(target) : ""));
      } else if (kind === "exercise") {
        link.setAttribute("href", "/exercise?quick=1" + (isPast ? "&day=" + encodeURIComponent(target) : ""));
      }
    });
  }

  function openPlusQtySheet(foodId, opts) {
    if (!plusQtySheet || !plusQtyScrim || !foodId || plusBusy) return;
    plusBusy = true;
    var today = getAppToday();
    var target = (opts && opts.date) || plusTargetDate || today;
    var meal = (opts && opts.meal) || "";
    var url = "/diary/quick-sheet?food_id=" + encodeURIComponent(String(foodId));
    if (target && target !== today) url += "&date=" + encodeURIComponent(target);
    if (meal) url += "&meal=" + encodeURIComponent(String(meal));
    fetch(url, {
      credentials: "same-origin",
    }).then(function (resp) {
      if (!resp.ok) throw new Error("http " + resp.status);
      return resp.text();
    }).then(function (html) {
      plusQtySheet.innerHTML = html;
      if (opts && opts.edit) applyQtyEditMode(opts.edit);
      updatePlusQtyPreview();
      plusQtyCtrl.open(isMobileWidth());
    }).catch(function () {
      showToast("加载食物信息失败，请稍后重试。");
    }).finally(function () { plusBusy = false; });
  }

  function openPlusSheet() {
    if (!plusSheet || !plusScrim || plusCtrl.isOpen()) return;
    resetMultiAdd("plus");
    plusTargetDate = getPageCtxDate();
    syncPlusTargetDateUI();
    closeWaterEdit();
    var kind = getSavedPlusTab();
    setPlusTabUI(kind);
    plusCtrl.open(true);
    var listEl = document.getElementById("plus-quick-list");
    if (listEl && window.htmx) {
      window.htmx.ajax("GET", "/diary/quick-foods?kind=" + encodeURIComponent(kind), {
        target: "#plus-quick-list",
        swap: "innerHTML",
      });
    }
  }

  function closePlusAndReload() {
    closeBottomSheets([plusQtyCtrl, plusCtrl], function () { window.location.reload(); });
  }

  // ---------- ＋ 面板快捷喝水：短按记一次默认量；长按约 0.5 秒就地出现输入框（任务 055） ----------
  var QUICK_WATER_MIN = 50;
  var QUICK_WATER_MAX = 2000;
  var QUICK_WATER_HOLD_MS = 500;
  var waterLongFired = false;

  // 输入框只在 ＋ 面板里（任务 067 起饮食页改用常用杯量 + 自定义输入）
  var waterEditBox = null;

  function getWaterEdit() {
    return plusSheet ? plusSheet.querySelector("[data-plus-water-edit]") : null;
  }

  function setWaterEditError(box, text) {
    var err = box ? box.querySelector("[data-plus-water-err]") : null;
    if (!err) return;
    err.textContent = text || "";
    err.hidden = !text;
  }

  function closeWaterEdit(box) {
    box = box || getWaterEdit();
    if (!box) return;
    box.hidden = true;
    setWaterEditError(box, "");
    var input = box.querySelector("[data-plus-water-input]");
    if (input) input.blur();
    if (waterEditBox === box) waterEditBox = null;
  }

  function focusWaterEdit() {
    var box = waterEditBox;
    var input = box ? box.querySelector("[data-plus-water-input]") : null;
    if (!input || box.hidden) return;
    input.focus();
    try { input.select(); } catch (e) { /* 忽略 */ }
    if (window.FitlogApp && typeof window.FitlogApp.showKeyboard === "function") {
      try { window.FitlogApp.showKeyboard(); } catch (e) { /* 忽略 */ }
    }
  }

  function openWaterEdit(btn) {
    var box = getWaterEdit();
    var input = box ? box.querySelector("[data-plus-water-input]") : null;
    if (!box || !input) return;
    input.value = btn.getAttribute("data-plus-water") || "300";
    setWaterEditError(box, "");
    box.hidden = false;
    waterEditBox = box;
    focusWaterEdit();
  }

  function setQuickWaterButton(ml) {
    document.querySelectorAll("[data-plus-water]").forEach(function (b) {
      b.setAttribute("data-plus-water", String(ml));
      var inDiary = b.closest && b.closest("#diary-water");
      b.setAttribute("aria-label", inDiary ? ("喝水 " + ml + " 毫升") : ("喝水 " + ml + " 毫升，长按改量"));
      var label = b.querySelector("[data-plus-water-label]");
      if (label) label.textContent = "+" + ml + "ml";
    });
  }

  // 记一次饮水；setDefault 为真时同时把这个量存成新的快捷默认量。
  // diaryDate 有值表示是在饮食页的饮水卡里点的：记到这一天，不碰 ＋ 面板；否则记到 ＋ 面板当前的目标日期
  function recordPlusWater(amount, setDefault, diaryDate, onSuccess) {
    if (plusBusy) return;
    plusBusy = true;
    var todayStr = getAppToday();
    var targetDate = diaryDate || plusTargetDate || todayStr;
    fetch("/water", {
      method: "POST",
      body: new URLSearchParams({ add: String(amount), date: targetDate }),
      credentials: "same-origin",
    }).then(function (resp) {
      if (!resp.ok) throw new Error("http " + resp.status);
      return resp.text();
    }).then(function (html) {
      if (html.indexOf('class="notice err"') !== -1) throw new Error("rejected");
      var saveDefault = setDefault
        ? fetch("/settings/quick-water", {
          method: "POST",
          body: new URLSearchParams({ ml: String(amount) }),
          credentials: "same-origin",
        }).then(function (r) { if (r.ok) setQuickWaterButton(amount); }, function () { /* 默认量没存上不影响这次记录 */ })
        : Promise.resolve();
      return saveDefault.then(function () { return html; });
    }).then(function (html) {
      var msg = targetDate !== todayStr
        ? ("已记 " + amount + " ml 到 " + formatShortDate(targetDate))
        : ("已记 " + amount + " ml");
      var cur = normPathname(window.location.pathname);
      if (cur === "/") {
        queueToast({ message: msg, tone: "info", undoWater: { amount: amount, date: targetDate } });
        closePlusAndReload();
        return;
      }
      if (diaryDate) {
        applyDiaryWaterHtml(html, targetDate);
        // 重画后的饮水卡里按钮写的是重画前的默认量，这里再对一次
        if (setDefault) setQuickWaterButton(amount);
      } else {
        closeWaterEdit();
        plusCtrl.close(false);
        if (cur === "/diary") applyDiaryWaterHtml(html, targetDate);
      }
      showWaterUndoToast(msg, amount, targetDate);
      if (typeof onSuccess === "function") onSuccess();
    }).catch(function () {
      showToast("记录饮水失败，请稍后重试。");
    }).finally(function () { plusBusy = false; });
  }

  function submitWaterEdit() {
    var box = getWaterEdit();
    var input = box ? box.querySelector("[data-plus-water-input]") : null;
    if (!input) return;
    var raw = (input.value || "").trim();
    var ml = /^\d+$/.test(raw) ? Number(raw) : NaN;
    if (!isFinite(ml) || ml < QUICK_WATER_MIN || ml > QUICK_WATER_MAX) {
      setWaterEditError(box, "请输入 " + QUICK_WATER_MIN + "–" + QUICK_WATER_MAX + " 之间的整数");
      return;
    }
    setWaterEditError(box, "");
    recordPlusWater(ml, true, "");
  }

  function setDiaryCustomWaterError(card, text) {
    var err = card ? card.querySelector("[data-water-custom-err]") : null;
    if (!err) return;
    err.textContent = text || "";
    err.hidden = !text;
  }

  function submitDiaryCustomWater(from) {
    var card = (from && from.closest) ? from.closest("#diary-water") : document.getElementById("diary-water");
    var input = card ? card.querySelector("[data-water-custom-input]") : null;
    if (!input) return;
    var raw = (input.value || "").trim();
    var ml = /^\d+$/.test(raw) ? Number(raw) : NaN;
    if (!isFinite(ml) || ml < 1 || ml > 5000) {
      setDiaryCustomWaterError(card, "请输入 1–5000 的整数");
      return;
    }
    setDiaryCustomWaterError(card, "");
    var diaryDate = card.getAttribute("data-water-date") || "";
    recordPlusWater(ml, false, diaryDate, function () {
      var curInput = document.querySelector("#diary-water [data-water-custom-input]");
      if (curInput) curInput.value = "";
    });
  }

  (function initWaterLongPress() {
    // 监听放在 document 上：＋ 面板里的按钮和饮食页饮水卡里的按钮（卡片会被整块重画）共用同一套长按逻辑
    var timer = null;
    var startX = 0;
    var startY = 0;
    var pressBtn = null;

    function cancelHold() {
      if (timer) { clearTimeout(timer); timer = null; }
    }

    document.addEventListener("pointerdown", function (evt) {
      var btn = evt.target.closest ? evt.target.closest("[data-plus-water]") : null;
      if (!btn || (btn.closest && btn.closest("#diary-water")) || (evt.pointerType === "mouse" && evt.button !== 0)) return;
      waterLongFired = false;
      pressBtn = btn;
      startX = evt.clientX;
      startY = evt.clientY;
      cancelHold();
      timer = setTimeout(function () {
        timer = null;
        waterLongFired = true;
        openWaterEdit(btn);
      }, QUICK_WATER_HOLD_MS);
    });
    document.addEventListener("pointermove", function (evt) {
      if (!timer) return;
      if (Math.abs(evt.clientX - startX) > 10 || Math.abs(evt.clientY - startY) > 10) cancelHold();
    });
    function onRelease() {
      cancelHold();
      if (waterLongFired) {
        // 手指松开：此时再聚焦一次（有用户手势，安卓才肯弹键盘）；紧随其后的 click 由 click 处理函数吞掉
        focusWaterEdit();
        setTimeout(focusWaterEdit, 80);
        setTimeout(function () { waterLongFired = false; }, 400);
      }
      pressBtn = null;
    }
    document.addEventListener("pointerup", onRelease);
    document.addEventListener("pointercancel", function () { cancelHold(); setTimeout(function () { waterLongFired = false; }, 400); });
    // 长按弹出输入框后版面会往上推，松手时手指下面可能已经是别的按钮（例如 ×）：
    // 长按之后紧跟着的第一次 click 不论落在哪里都吞掉，不能触发任何操作
    document.addEventListener("click", function (evt) {
      if (!waterLongFired) return;
      waterLongFired = false;
      evt.preventDefault();
      evt.stopPropagation();
      setTimeout(focusWaterEdit, 0);
    }, true);
    // 松手时浏览器补发的 mousedown 会把焦点从输入框抢走：长按之后这一下不让它改焦点
    document.addEventListener("mousedown", function (evt) {
      if (waterLongFired) evt.preventDefault();
    }, true);
    // 长按期间不弹系统右键菜单 / 文字选择
    document.addEventListener("contextmenu", function (evt) {
      if (evt.target.closest && evt.target.closest("[data-plus-water]")) evt.preventDefault();
    });
    document.addEventListener("selectstart", function (evt) {
      if (evt.target.closest && evt.target.closest("[data-plus-water]")) evt.preventDefault();
    });
    document.addEventListener("keydown", function (evt) {
      if (evt.key === "Enter" && evt.target && evt.target.hasAttribute) {
        if (evt.target.hasAttribute("data-plus-water-input")) {
          evt.preventDefault();
          submitWaterEdit();
        } else if (evt.target.hasAttribute("data-water-custom-input")) {
          evt.preventDefault();
          submitDiaryCustomWater(evt.target);
        }
      }
    });
    document.addEventListener("input", function (evt) {
      if (evt.target && evt.target.hasAttribute) {
        if (evt.target.hasAttribute("data-plus-water-input")) {
          setWaterEditError(getWaterEdit(), "");
        } else if (evt.target.hasAttribute("data-water-custom-input")) {
          setDiaryCustomWaterError(evt.target.closest ? evt.target.closest("#diary-water") : null, "");
        }
      }
    });
  })();

  if (plusQtySheet) {
    var pqtyDragStartY = 0;
    var pqtyDragStartX = 0;
    var pqtyDragDy = 0;
    var pqtyDragTracking = false;
    var pqtyDragging = false;
    plusQtySheet.addEventListener("touchstart", function (evt) {
      if (!plusQtyCtrl.isOpen() || !evt.touches || evt.touches.length !== 1) return;
      var inDragHead = Boolean(evt.target && evt.target.closest && evt.target.closest("[data-pqty-drag]"));
      var bodyEl = plusQtySheet.querySelector(".pqty-body");
      var atTop = !bodyEl || bodyEl.scrollTop <= 0;
      if (!inDragHead && !atTop) return;
      pqtyDragStartY = evt.touches[0].clientY;
      pqtyDragStartX = evt.touches[0].clientX;
      pqtyDragDy = 0;
      pqtyDragTracking = true;
      pqtyDragging = false;
    }, { passive: true });
    plusQtySheet.addEventListener("touchmove", function (evt) {
      if (!pqtyDragTracking || !evt.touches || evt.touches.length !== 1) return;
      var dy = evt.touches[0].clientY - pqtyDragStartY;
      var dx = evt.touches[0].clientX - pqtyDragStartX;
      if (!pqtyDragging) {
        if (dy > 8 && dy > Math.abs(dx)) {
          pqtyDragging = true;
          plusQtySheet.style.transition = "none";
        } else if (Math.abs(dx) > 10 || dy < -8) {
          pqtyDragTracking = false;
          return;
        } else {
          return;
        }
      }
      if (dy < 0) dy = 0;
      pqtyDragDy = dy;
      plusQtySheet.style.transform = "translateY(" + dy + "px)";
      evt.preventDefault();
    }, { passive: false });
    function finishPqtyDrag() {
      if (!pqtyDragTracking && !pqtyDragging) return;
      var shouldClose = pqtyDragging && pqtyDragDy >= 64;
      pqtyDragTracking = false;
      pqtyDragging = false;
      pqtyDragDy = 0;
      plusQtySheet.style.transition = "";
      if (shouldClose) {
        plusQtySheet.style.transform = "";
        plusQtyCtrl.close(false);
      } else {
        plusQtySheet.style.transform = "";
      }
    }
    plusQtySheet.addEventListener("touchend", finishPqtyDrag, { passive: true });
    plusQtySheet.addEventListener("touchcancel", finishPqtyDrag, { passive: true });

    plusQtySheet.addEventListener("input", function (evt) {
      if (evt.target && evt.target.hasAttribute && evt.target.hasAttribute("data-pqty-grams")) {
        updatePlusQtyPreview();
      }
    });
    plusQtySheet.addEventListener("keydown", function (evt) {
      if (evt.key === "Enter" && evt.target && evt.target.hasAttribute && evt.target.hasAttribute("data-pqty-grams")) {
        evt.preventDefault();
        evt.target.blur();
      }
    });
  }

  // ---------- 手机饮食页：添加抽屉（遮罩 + 返回键/ESC 关闭 + 复制前一天）、条目展开、饮水展开 ----------
  function getDiaryAddSheet() { return document.getElementById("diary-add-sheet"); }
  function getDiaryAddScrim() { return document.getElementById("diary-add-scrim"); }

  var diaryAddCtrl = createBottomSheet({
    name: "diary-add",
    isOpen: function () {
      var sheet = getDiaryAddSheet();
      return Boolean(sheet && sheet.classList.contains("is-open"));
    },
    showDom: function () {
      var sheet = getDiaryAddSheet();
      var scrim = getDiaryAddScrim();
      if (!sheet || !scrim) return;
      scrim.hidden = false;
      sheet.classList.add("is-open");
      document.body.classList.add("diary-add-open");
    },
    hideDom: function () {
      var sheet = getDiaryAddSheet();
      var scrim = getDiaryAddScrim();
      if (scrim) scrim.hidden = true;
      if (sheet) sheet.classList.remove("is-open");
      document.body.classList.remove("diary-add-open");
      onMultiSheetClosed("diary");
    },
  });

  function syncDiarySheetMeta() {
    var sheet = getDiaryAddSheet();
    if (!sheet) return;
    var sel = sheet.querySelector("#diary-add [data-meal-sync]");
    if (!sel) return;
    var mealKey = sel.value;
    var opt = sel.options ? sel.options[sel.selectedIndex] : null;
    var label = sheet.getAttribute("data-m-" + mealKey + "-label") || (opt ? opt.textContent : "") || "";
    var titleEl = sheet.querySelector("[data-sheet-meal-name]");
    if (titleEl) titleEl.textContent = label;
    var copyBtn = sheet.querySelector("[data-sheet-copy]");
    if (copyBtn) {
      var ycnt = Number(sheet.getAttribute("data-m-" + mealKey + "-yesterday") || "0");
      var ecnt = Number(sheet.getAttribute("data-m-" + mealKey + "-entries") || "0");
      var textEl = copyBtn.querySelector("[data-sheet-copy-text]");
      if (ycnt > 0) {
        copyBtn.hidden = false;
        copyBtn.setAttribute("data-meal", mealKey);
        copyBtn.setAttribute("data-label", label);
        copyBtn.setAttribute("data-count", String(ycnt));
        copyBtn.setAttribute("data-has-entries", ecnt > 0 ? "1" : "0");
        if (textEl) textEl.textContent = "复制前一天" + label + "（" + ycnt + " 条）";
      } else {
        copyBtn.hidden = true;
      }
    }
  }

  function syncDiarySheetMaxHeight() {
    var sheet = getDiaryAddSheet();
    if (!sheet) return;
    if (!isMobileWidth()) {
      sheet.style.removeProperty("--sheet-max-h");
      return;
    }
    var vv = window.visualViewport;
    var h = (vv && vv.height) ? vv.height : window.innerHeight;
    if (h > 0) sheet.style.setProperty("--sheet-max-h", Math.floor(h * 0.9) + "px");
  }

  if (window.visualViewport && typeof window.visualViewport.addEventListener === "function") {
    window.visualViewport.addEventListener("resize", function () {
      if (diaryAddCtrl.isOpen()) syncDiarySheetMaxHeight();
      if (plusQtyCtrl.isOpen()) syncPlusQtyMaxHeight();
      if (quickModalCtrl && quickModalCtrl.isOpen()) syncQuickModalMaxHeight();
      if (sheetSelectCtrl && sheetSelectCtrl.isOpen()) syncSheetSelectMaxHeight();
    });
  }
  window.addEventListener("resize", function () {
    if (diaryAddCtrl.isOpen()) syncDiarySheetMaxHeight();
    if (plusQtyCtrl.isOpen()) syncPlusQtyMaxHeight();
    if (quickModalCtrl && quickModalCtrl.isOpen()) syncQuickModalMaxHeight();
    if (sheetSelectCtrl && sheetSelectCtrl.isOpen()) syncSheetSelectMaxHeight();
  });

  function syncAutoDiaryMeal(meal) {
    var sheet = getDiaryAddSheet();
    if (!sheet || sheet.getAttribute("data-meal-auto") !== "1") return;
    var targetMeal = meal || currentDefaultMeal();
    sheet.querySelectorAll("[data-meal-sync]").forEach(function (sel) {
      sel.value = targetMeal;
    });
    syncDiarySheetMeta();
  }

  function openDiaryAddSheet(mealKey, shouldPush, explicitTab) {
    var sheet = getDiaryAddSheet();
    var scrim = getDiaryAddScrim();
    if (!sheet || !scrim) return;
    if (!diaryAddCtrl.isOpen()) resetMultiAdd("diary");
    if (mealKey) {
      sheet.removeAttribute("data-meal-auto");
      sheet.querySelectorAll("[data-meal-sync]").forEach(function (sel) {
        sel.value = mealKey;
      });
    } else if (sheet.getAttribute("data-meal-auto") === "1") {
      var autoMeal = currentDefaultMeal();
      sheet.querySelectorAll("[data-meal-sync]").forEach(function (sel) {
        sel.value = autoMeal;
      });
    }
    if (!explicitTab && !document.getElementById("quick-confirm")) {
      restoreSavedAddTab(true);
    }
    syncDiarySheetMeta();
    syncDiarySheetMaxHeight();
    diaryAddCtrl.open(shouldPush);
  }

  // ---------- 手机设置页「通用」分页的底部面板（导出数据 / 备份与恢复 / 通知权限）（防误触：先选后点确认 + 2 秒防连点） ----------
  var sdSelectedExportUrl = "";
  var sdCooldownUntil = 0;
  var sdCooldownTimer = null;

  function isSdCoolingDown() {
    return Date.now() < sdCooldownUntil;
  }

  function syncSdDownloadButtons() {
    var cooling = isSdCoolingDown();
    var expSheet = document.getElementById("sd-export-sheet");
    if (expSheet) {
      var expBtn = expSheet.querySelector("[data-sd-export-submit]");
      if (expBtn) expBtn.disabled = cooling || !sdSelectedExportUrl;
    }
    var bakBtn = document.querySelector("[data-sd-backup-download]");
    if (bakBtn) bakBtn.disabled = cooling;
  }

  function startSdDownloadCooldown() {
    sdCooldownUntil = Date.now() + 2000;
    syncSdDownloadButtons();
    clearTimeout(sdCooldownTimer);
    sdCooldownTimer = setTimeout(function () {
      sdCooldownUntil = 0;
      syncSdDownloadButtons();
    }, 2000);
  }

  function resetSdExportSelection() {
    sdSelectedExportUrl = "";
    var expSheet = document.getElementById("sd-export-sheet");
    if (!expSheet) return;
    expSheet.querySelectorAll(".sd-opt[data-sd-export-url]").forEach(function (opt) {
      opt.classList.remove("is-selected");
      opt.setAttribute("aria-checked", "false");
    });
    syncSdDownloadButtons();
  }

  function makeSdSheetCtrl(name, sheetId) {
    return createBottomSheet({
      name: name,
      isOpen: function () {
        var el = document.getElementById(sheetId);
        return Boolean(el && !el.hidden);
      },
      showDom: function () {
        var el = document.getElementById(sheetId);
        var scrim = document.getElementById("sd-scrim");
        if (!el || !scrim) return;
        scrim.hidden = false;
        el.hidden = false;
        document.body.classList.add("sd-sheet-open");
      },
      hideDom: function () {
        var el = document.getElementById(sheetId);
        var scrim = document.getElementById("sd-scrim");
        if (el) el.hidden = true;
        var anySdOpen = ["sd-export-sheet", "sd-backup-sheet", "sd-notify-sheet", "sd-update-sheet", "sd-privacy-sheet"].some(function (id) {
          var node = document.getElementById(id);
          return Boolean(node && !node.hidden);
        });
        if (!anySdOpen) {
          if (scrim) scrim.hidden = true;
          document.body.classList.remove("sd-sheet-open");
        }
      },
    });
  }

  var sdExportCtrl = makeSdSheetCtrl("sd-export", "sd-export-sheet");
  var sdBackupCtrl = makeSdSheetCtrl("sd-backup", "sd-backup-sheet");
  var sdNotifyCtrl = makeSdSheetCtrl("sd-notify", "sd-notify-sheet");
  var sdPrivacyCtrl = makeSdSheetCtrl("sd-privacy", "sd-privacy-sheet");
  var sdUpdateCtrl = makeSdSheetCtrl("sd-update", "sd-update-sheet");
  // 软件更新面板由 update.js 填内容后打开（任务 062）
  window.fitlogUpdateSheet = {
    open: function () { if (!sdUpdateCtrl.isOpen()) sdUpdateCtrl.open(true); },
    isOpen: function () { return sdUpdateCtrl.isOpen(); },
  };

  quickModalCtrl = createBottomSheet({
    name: "quick-add",
    isOpen: function () {
      var dlg = document.getElementById("quick-add-dialog");
      return Boolean(dlg && dlg.open);
    },
    showDom: function () {
      var dlg = document.getElementById("quick-add-dialog");
      if (dlg && !dlg.open) showDialog(dlg);
    },
    hideDom: function () {
      var dlg = document.getElementById("quick-add-dialog");
      if (dlg && dlg.open) closeDialog(dlg);
    },
  });
  openAutoDialogs();

  // ---------- 应用自己的确认框（手机底部抽屉 / 电脑居中卡片，嵌套返回键管理） ----------
  var confirmPendingResolve = null;

  function ensureConfirmDialog() {
    var dlg = document.getElementById("app-confirm-dialog");
    if (dlg) {
      if (!dlg.querySelector("[data-aconf-field]")) {
        var acts = dlg.querySelector(".aconf-acts");
        if (acts && acts.parentNode) {
          var field = document.createElement("div");
          field.className = "aconf-field";
          field.setAttribute("data-aconf-field", "");
          field.hidden = true;
          field.innerHTML =
            '<div class="aconf-input-row">' +
              '<input type="text" class="aconf-input" data-aconf-input inputmode="numeric" autocomplete="off">' +
              '<span class="aconf-suffix" data-aconf-suffix hidden></span>' +
            '</div>' +
            '<p class="aconf-err" data-aconf-err hidden role="alert"></p>';
          acts.parentNode.insertBefore(field, acts);
        }
      }
      return dlg;
    }
    dlg = document.createElement("dialog");
    dlg.id = "app-confirm-dialog";
    dlg.className = "aconf-dialog";
    dlg.setAttribute("aria-labelledby", "aconf-title");
    dlg.setAttribute("aria-describedby", "aconf-msg");
    dlg.innerHTML =
      '<div class="aconf-inner">' +
        '<div class="aconf-grab" data-aconf-drag aria-hidden="true"></div>' +
        '<div class="aconf-ic" data-aconf-ic aria-hidden="true"></div>' +
        '<h3 id="aconf-title" class="aconf-title" data-aconf-title>确定吗？</h3>' +
        '<p id="aconf-msg" class="aconf-msg" data-aconf-msg></p>' +
        '<div class="aconf-field" data-aconf-field hidden>' +
          '<div class="aconf-input-row">' +
            '<input type="text" class="aconf-input" data-aconf-input inputmode="numeric" autocomplete="off">' +
            '<span class="aconf-suffix" data-aconf-suffix hidden></span>' +
          '</div>' +
          '<p class="aconf-err" data-aconf-err hidden role="alert"></p>' +
        '</div>' +
        '<div class="aconf-acts">' +
          '<button type="button" class="aconf-btn aconf-ok" data-aconf-ok>确定</button>' +
          '<button type="button" class="aconf-btn aconf-extra" data-aconf-extra hidden></button>' +
          '<button type="button" class="aconf-btn aconf-cancel" data-aconf-cancel>取消</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(dlg);
    return dlg;
  }

  var confirmCtrl = createBottomSheet({
    name: "app-confirm",
    nested: true,
    isOpen: function () {
      var dlg = document.getElementById("app-confirm-dialog");
      return Boolean(dlg && dlg.open);
    },
    showDom: function () {
      var dlg = ensureConfirmDialog();
      dlg.style.transform = "";
      dlg.style.transition = "";
      if (!dlg.open) {
        if (typeof dlg.showModal === "function") dlg.showModal();
        else dlg.setAttribute("open", "");
      }
      document.body.classList.add("aconf-open");
    },
    hideDom: function () {
      var dlg = document.getElementById("app-confirm-dialog");
      if (dlg) {
        dlg.style.transform = "";
        dlg.style.transition = "";
        if (dlg.open) closeDialog(dlg);
      }
      document.body.classList.remove("aconf-open");
      confirmInputSpec = null;
      if (confirmPendingResolve) {
        var fn = confirmPendingResolve;
        confirmPendingResolve = null;
        fn(false);
      }
    },
  });

  // 任务 058：确认框可以有第三个按钮（opts.extraLabel → 结果 "extra"）；取消按钮可以指定自己的结果（opts.cancelValue），
  // 点遮罩 / Esc 仍然是 false。任务 068：可选输入框（opts.input → 主按钮校验通过后返回 {action: "ok", value}）。
  // 没用到这些扩展项的调用照旧只拿到 true / false。
  var confirmCancelValue = false;
  var confirmInputSpec = null;
  function settleConfirm(result) {
    var fn = confirmPendingResolve;
    confirmPendingResolve = null;
    confirmInputSpec = null;
    confirmCtrl.close(false, function () {
      if (fn) {
        if (typeof result === "string" || (result && typeof result === "object")) fn(result);
        else fn(Boolean(result));
      }
    });
  }

  function validateConfirmInput(dlg) {
    if (!confirmInputSpec) return { ok: true };
    var inputEl = dlg.querySelector("[data-aconf-input]");
    var errEl = dlg.querySelector("[data-aconf-err]");
    var raw = inputEl ? inputEl.value.trim() : "";
    var spec = confirmInputSpec;
    var errMsg = "";
    if (typeof spec.validate === "function") {
      errMsg = spec.validate(raw) || "";
    } else {
      var needInt = spec.integer !== false;
      var num = Number(raw);
      var valid = raw !== "" && !isNaN(num) && (!needInt || /^\d+$/.test(raw));
      if (valid && spec.min !== undefined && num < spec.min) valid = false;
      if (valid && spec.max !== undefined && num > spec.max) valid = false;
      if (!valid) {
        errMsg = spec.error || (
          spec.min !== undefined && spec.max !== undefined
            ? "请填写 " + spec.min + "–" + spec.max + " 的整数"
            : "请填写有效数值"
        );
      }
    }
    if (errMsg) {
      if (errEl) { errEl.textContent = errMsg; errEl.hidden = false; }
      if (inputEl) { inputEl.classList.add("is-invalid"); inputEl.focus(); }
      return { ok: false };
    }
    if (errEl) { errEl.textContent = ""; errEl.hidden = true; }
    if (inputEl) inputEl.classList.remove("is-invalid");
    return { ok: true, value: raw };
  }

  function appConfirm(opts) {
    opts = opts || {};
    var dlg = ensureConfirmDialog();
    if (confirmPendingResolve) {
      var prev = confirmPendingResolve;
      confirmPendingResolve = null;
      prev(false);
    }
    var danger = Boolean(opts.danger);
    var icEl = dlg.querySelector("[data-aconf-ic]");
    var titleEl = dlg.querySelector("[data-aconf-title]");
    var msgEl = dlg.querySelector("[data-aconf-msg]");
    var fieldEl = dlg.querySelector("[data-aconf-field]");
    var inputEl = dlg.querySelector("[data-aconf-input]");
    var suffixEl = dlg.querySelector("[data-aconf-suffix]");
    var errEl = dlg.querySelector("[data-aconf-err]");
    var okBtn = dlg.querySelector("[data-aconf-ok]");
    var cancelBtn = dlg.querySelector("[data-aconf-cancel]");
    if (icEl) {
      icEl.textContent = danger ? "🗑️" : "⚠️";
      icEl.classList.toggle("is-danger", danger);
    }
    if (titleEl) titleEl.textContent = opts.title || "确定吗？";
    if (msgEl) {
      var text = opts.message || "";
      msgEl.textContent = text;
      msgEl.hidden = !text;
    }
    confirmInputSpec = (opts.input && typeof opts.input === "object") ? opts.input : null;
    dlg.classList.toggle("has-input", Boolean(confirmInputSpec));
    if (fieldEl) fieldEl.hidden = !confirmInputSpec;
    if (errEl) { errEl.textContent = ""; errEl.hidden = true; }
    if (inputEl) {
      inputEl.classList.remove("is-invalid");
      if (confirmInputSpec) {
        inputEl.value = confirmInputSpec.value === undefined || confirmInputSpec.value === null
          ? "" : String(confirmInputSpec.value);
        inputEl.setAttribute("inputmode", confirmInputSpec.inputmode || "numeric");
        if (confirmInputSpec.placeholder) inputEl.placeholder = confirmInputSpec.placeholder;
        else inputEl.removeAttribute("placeholder");
        if (confirmInputSpec.label) inputEl.setAttribute("aria-label", confirmInputSpec.label);
        else inputEl.removeAttribute("aria-label");
      } else {
        inputEl.value = "";
      }
    }
    if (suffixEl) {
      var sfx = confirmInputSpec && confirmInputSpec.suffix ? String(confirmInputSpec.suffix) : "";
      suffixEl.textContent = sfx;
      suffixEl.hidden = !sfx;
    }
    if (okBtn) {
      okBtn.textContent = opts.okLabel || "确定";
      okBtn.classList.toggle("is-danger", danger);
    }
    if (cancelBtn) cancelBtn.textContent = opts.cancelLabel || "取消";
    var extraBtn = dlg.querySelector("[data-aconf-extra]");
    if (extraBtn) {
      extraBtn.textContent = opts.extraLabel || "";
      extraBtn.hidden = !opts.extraLabel;
      extraBtn.classList.toggle("is-danger", Boolean(opts.extraDanger));
    }
    confirmCancelValue = opts.cancelValue === undefined ? false : opts.cancelValue;

    return new Promise(function (resolve) {
      confirmPendingResolve = resolve;
      var mobile = isMobileWidth();
      confirmCtrl.open(mobile);
      var focusTarget = (confirmInputSpec && !mobile && inputEl) ? inputEl : cancelBtn;
      if (focusTarget) {
        focusTarget.focus();
        setTimeout(function () {
          if (dlg.open && focusTarget) {
            focusTarget.focus();
            if (focusTarget === inputEl && typeof inputEl.select === "function") inputEl.select();
          }
        }, 0);
      }
    });
  }

  window.appConfirm = appConfirm;

  document.addEventListener("click", function (evt) {
    var dlg = document.getElementById("app-confirm-dialog");
    if (!dlg || !dlg.open) return;
    if (evt.target === dlg) {
      settleConfirm(false);
      return;
    }
    if (evt.target.closest && evt.target.closest("[data-aconf-ok]")) {
      if (confirmInputSpec) {
        var check = validateConfirmInput(dlg);
        if (!check.ok) return;
        settleConfirm({ action: "ok", value: check.value });
      } else {
        settleConfirm(true);
      }
      return;
    }
    if (evt.target.closest && evt.target.closest("[data-aconf-extra]")) {
      settleConfirm("extra");
      return;
    }
    if (evt.target.closest && evt.target.closest("[data-aconf-cancel]")) {
      settleConfirm(confirmCancelValue);
    }
  });

  document.addEventListener("input", function (evt) {
    var t = evt.target;
    if (!t || !t.hasAttribute || !t.hasAttribute("data-aconf-input")) return;
    t.classList.remove("is-invalid");
    var dlg = document.getElementById("app-confirm-dialog");
    var errEl = dlg && dlg.querySelector("[data-aconf-err]");
    if (errEl) { errEl.textContent = ""; errEl.hidden = true; }
  });

  document.addEventListener("keydown", function (evt) {
    if (evt.key !== "Enter") return;
    var t = evt.target;
    if (!t || !t.hasAttribute || !t.hasAttribute("data-aconf-input")) return;
    var dlg = document.getElementById("app-confirm-dialog");
    if (!dlg || !dlg.open || !confirmInputSpec) return;
    evt.preventDefault();
    var check = validateConfirmInput(dlg);
    if (check.ok) settleConfirm({ action: "ok", value: check.value });
  });

  document.addEventListener("cancel", function (evt) {
    if (evt.target && evt.target.id === "app-confirm-dialog") {
      evt.preventDefault();
      settleConfirm(false);
    }
  }, true);

  // 确认框手机端往下拖关闭
  (function initConfirmDrag() {
    var startY = 0, startX = 0, dy = 0, tracking = false, dragging = false;
    function getInner() {
      var dlg = document.getElementById("app-confirm-dialog");
      return (dlg && dlg.open) ? dlg.querySelector(".aconf-inner") : null;
    }
    document.addEventListener("touchstart", function (evt) {
      var inner = getInner();
      if (!inner || !isMobileWidth() || !evt.touches || evt.touches.length !== 1) return;
      if (!inner.contains(evt.target)) return;
      startY = evt.touches[0].clientY;
      startX = evt.touches[0].clientX;
      dy = 0;
      tracking = true;
      dragging = false;
    }, { passive: true });
    document.addEventListener("touchmove", function (evt) {
      if (!tracking || !evt.touches || evt.touches.length !== 1) return;
      var inner = getInner();
      if (!inner) { tracking = false; return; }
      var curDy = evt.touches[0].clientY - startY;
      var curDx = evt.touches[0].clientX - startX;
      if (!dragging) {
        if (curDy > 8 && curDy > Math.abs(curDx)) {
          dragging = true;
          inner.style.transition = "none";
        } else if (Math.abs(curDx) > 10 || curDy < -8) {
          tracking = false;
          return;
        } else {
          return;
        }
      }
      if (curDy < 0) curDy = 0;
      dy = curDy;
      inner.style.transform = "translateY(" + curDy + "px)";
      evt.preventDefault();
    }, { passive: false });
    function finishDrag() {
      if (!tracking && !dragging) return;
      var inner = getInner();
      var shouldClose = dragging && dy >= 64;
      tracking = false;
      dragging = false;
      dy = 0;
      if (inner) {
        inner.style.transition = "";
        inner.style.transform = "";
      }
      if (shouldClose) settleConfirm(false);
    }
    document.addEventListener("touchend", finishDrag, { passive: true });
    document.addEventListener("touchcancel", finishDrag, { passive: true });
  })();

  function openSdSheet(kind) {
    if (kind === "export") {
      resetSdExportSelection();
      sdExportCtrl.open(true);
    } else if (kind === "backup") {
      syncSdDownloadButtons();
      sdBackupCtrl.open(true);
    } else if (kind === "notify") {
      sdNotifyCtrl.open(true);
    } else if (kind === "privacy") {
      sdPrivacyCtrl.open(true);
    }
  }

  function closeOpenSdSheet() {
    if (sdExportCtrl.isOpen()) { sdExportCtrl.close(false); return true; }
    if (sdBackupCtrl.isOpen()) { sdBackupCtrl.close(false); return true; }
    if (sdNotifyCtrl.isOpen()) { sdNotifyCtrl.close(false); return true; }
    if (sdPrivacyCtrl.isOpen()) { sdPrivacyCtrl.close(false); return true; }
    if (sdUpdateCtrl.isOpen()) { sdUpdateCtrl.close(false); return true; }
    return false;
  }

  document.addEventListener("change", function (evt) {
    var sel = evt.target;
    if (sel && sel.hasAttribute && sel.hasAttribute("data-meal-sync")) syncDiarySheetMeta();
  });

  // 添加抽屉标题里的餐次芯片：点开通用底部选择抽屉换餐；换完隐藏的 meal 字段、标题、复制前一天都跟着变
  function openDiaryMealPicker(chip) {
    var sheet = getDiaryAddSheet();
    var field = sheet ? sheet.querySelector("#diary-add [data-meal-sync]") : null;
    if (!field) return;
    var meals = [];
    try { meals = JSON.parse(chip.getAttribute("data-meals") || "[]"); } catch (e) { meals = []; }
    openSheetSelect({
      title: "选择餐次",
      options: meals.map(function (m) { return { value: m[0], label: m[1] }; }),
      value: field.value,
      searchable: false,
      onSelect: function (val) {
        if (!val || val === field.value) return;
        sheet.querySelectorAll("[data-meal-sync]").forEach(function (f) { f.value = val; });
        field.dispatchEvent(new Event("change", { bubbles: true }));
      },
    });
  }

  document.addEventListener("click", function (evt) {
    var chip = evt.target.closest ? evt.target.closest("[data-sheet-meal-pick]") : null;
    if (!chip) return;
    evt.preventDefault();
    openDiaryMealPicker(chip);
  });

  document.addEventListener("click", function (evt) {
    var toggle = evt.target.closest ? evt.target.closest("[data-plus-toggle]") : null;
    if (toggle) {
      if (plusCtrl.isOpen()) plusCtrl.close(false); else openPlusSheet();
      return;
    }
    if (plusScrim && evt.target === plusScrim) {
      plusCtrl.close(false);
      return;
    }
    var resetTodayBtn = evt.target.closest ? evt.target.closest("[data-plus-reset-today]") : null;
    if (resetTodayBtn) {
      plusTargetDate = getAppToday();
      syncPlusTargetDateUI();
      return;
    }
    var navLink = evt.target.closest ? evt.target.closest("[data-plus-nav]") : null;
    if (navLink) {
      plusCtrl.navigateOut(navLink.getAttribute("href"), evt);
      return;
    }
    var plusTab = evt.target.closest ? evt.target.closest("[data-plus-tab]") : null;
    if (plusTab) {
      var tabKind = plusTab.getAttribute("data-plus-tab") === "favorite" ? "favorite" : "frequent";
      savePlusTab(tabKind);
      setPlusTabUI(tabKind);
      return;
    }
    var voiceBtn = evt.target.closest ? evt.target.closest("[data-voice-input]") : null;
    if (voiceBtn) {
      activateQuickTab("quick");
      focusQuickVoice();
      return;
    }
    var sheetNav = evt.target.closest ? evt.target.closest("[data-sheet-nav]") : null;
    if (sheetNav && diaryAddCtrl.isOpen()) {
      diaryAddCtrl.navigateOut(sheetNav.getAttribute("href"), evt);
      return;
    }
    var sdOpenBtn = evt.target.closest ? evt.target.closest("[data-sd-open]") : null;
    if (sdOpenBtn) {
      openSdSheet(sdOpenBtn.getAttribute("data-sd-open"));
      return;
    }
    var sdCloseBtn = evt.target.closest ? evt.target.closest("[data-sd-close]") : null;
    if (sdCloseBtn || (evt.target && evt.target.id === "sd-scrim")) {
      closeOpenSdSheet();
      return;
    }
    var sdOpt = evt.target.closest ? evt.target.closest(".sd-opt[data-sd-export-url]") : null;
    if (sdOpt) {
      var expSheet = sdOpt.closest("#sd-export-sheet");
      if (expSheet) {
        expSheet.querySelectorAll(".sd-opt[data-sd-export-url]").forEach(function (other) {
          var active = other === sdOpt;
          other.classList.toggle("is-selected", active);
          other.setAttribute("aria-checked", active ? "true" : "false");
        });
      }
      sdSelectedExportUrl = sdOpt.getAttribute("data-sd-export-url") || "";
      syncSdDownloadButtons();
      return;
    }
    var sdExportSubmit = evt.target.closest ? evt.target.closest("[data-sd-export-submit]") : null;
    if (sdExportSubmit) {
      if (!sdSelectedExportUrl || sdExportSubmit.disabled || isSdCoolingDown()) return;
      var exportUrl = sdSelectedExportUrl;
      startSdDownloadCooldown();
      sdExportCtrl.close(false, function () { window.location.href = exportUrl; });
      return;
    }
    var sdBackupBtn = evt.target.closest ? evt.target.closest("[data-sd-backup-download]") : null;
    if (sdBackupBtn) {
      var backupUrl = sdBackupBtn.getAttribute("data-sd-backup-download") || "";
      if (!backupUrl || sdBackupBtn.disabled || isSdCoolingDown()) return;
      startSdDownloadCooldown();
      sdBackupCtrl.close(false, function () { window.location.href = backupUrl; });
      return;
    }
    var openDiaryBtn = evt.target.closest ? evt.target.closest("[data-open-diary-add]") : null;
    if (openDiaryBtn) {
      openDiaryAddSheet(openDiaryBtn.getAttribute("data-open-diary-add"), true);
      return;
    }
    var closeDiaryBtn = evt.target.closest ? evt.target.closest("[data-close-diary-add]") : null;
    if (closeDiaryBtn || (evt.target && evt.target.id === "diary-add-scrim")) {
      diaryAddCtrl.close(false);
      return;
    }
    var copyBtn = evt.target.closest ? evt.target.closest("[data-sheet-copy]") : null;
    if (copyBtn) {
      var sheet = getDiaryAddSheet();
      var dayVal = sheet ? sheet.getAttribute("data-day") : "";
      var mealKey = copyBtn.getAttribute("data-meal") || "";
      if (!dayVal || !mealKey) return;
      if (window.htmx) {
        window.htmx.ajax("POST", "/diary/copy", {
          target: "#diary-day",
          swap: "outerHTML",
          values: { date: dayVal, meal: mealKey },
        });
      }
      return;
    }
    var entryToggle = evt.target.closest ? evt.target.closest("[data-md-entry-toggle]") : null;
    if (entryToggle) {
      var wrap = entryToggle.closest(".md-it-wrap");
      var ops = wrap ? wrap.querySelector(".md-it-ops") : null;
      if (!ops) return;
      var willOpen = ops.hidden;
      document.querySelectorAll(".md-it-wrap .md-it-ops:not([hidden])").forEach(function (other) {
        if (other !== ops) {
          other.hidden = true;
          var btn = other.closest(".md-it-wrap") && other.closest(".md-it-wrap").querySelector("[data-md-entry-toggle]");
          if (btn) btn.setAttribute("aria-expanded", "false");
        }
      });
      ops.hidden = !willOpen;
      entryToggle.setAttribute("aria-expanded", willOpen ? "true" : "false");
      return;
    }
    var waterToggle = evt.target.closest ? evt.target.closest("[data-water-expand]") : null;
    if (waterToggle) {
      var waterCard = document.getElementById("diary-water");
      if (!waterCard) return;
      var expanded = waterCard.classList.toggle("is-expanded");
      waterToggle.setAttribute("aria-expanded", expanded ? "true" : "false");
      return;
    }
    var waterAddBtn = evt.target.closest ? evt.target.closest("[data-water-add]") : null;
    if (waterAddBtn) {
      var addMl = Number(waterAddBtn.getAttribute("data-water-add"));
      var addCard = waterAddBtn.closest ? waterAddBtn.closest("#diary-water") : null;
      if (addMl > 0) {
        recordPlusWater(addMl, false, addCard ? (addCard.getAttribute("data-water-date") || "") : "");
      }
      return;
    }
    var waterCustomBtn = evt.target.closest ? evt.target.closest("[data-water-custom-submit]") : null;
    if (waterCustomBtn) {
      submitDiaryCustomWater(waterCustomBtn);
      return;
    }
    var waterBtn = evt.target.closest ? evt.target.closest("[data-plus-water]") : null;
    if (waterBtn) {
      // 长按已经弹出输入框：松手后的这次 click 吞掉，不能再记一次
      if (waterLongFired) {
        waterLongFired = false;
        evt.preventDefault();
        return;
      }
      var amount = Number(waterBtn.getAttribute("data-plus-water")) || 300;
      var inDiaryCard = waterBtn.closest ? waterBtn.closest("#diary-water") : null;
      recordPlusWater(amount, false, inDiaryCard ? (inDiaryCard.getAttribute("data-water-date") || "") : "");
      return;
    }
    var waterSubmit = evt.target.closest ? evt.target.closest("[data-plus-water-submit]") : null;
    if (waterSubmit) {
      submitWaterEdit(waterSubmit);
      return;
    }
    var waterCancel = evt.target.closest ? evt.target.closest("[data-plus-water-cancel]") : null;
    if (waterCancel) {
      closeWaterEdit(getWaterEdit(waterCancel));
      return;
    }
    var recentBtn = evt.target.closest ? evt.target.closest("[data-recent-add]") : null;
    if (recentBtn) {
      if (!openMultiEdit("plus", recentBtn.getAttribute("data-recent-add"), {})) {
        openPlusQtySheet(recentBtn.getAttribute("data-recent-add"));
      }
      return;
    }
    var pqtyClose = evt.target.closest ? evt.target.closest("[data-pqty-close]") : null;
    if (pqtyClose || (plusQtyScrim && evt.target === plusQtyScrim)) {
      plusQtyCtrl.close(false);
      return;
    }
    var pqtyStep = evt.target.closest ? evt.target.closest("[data-pqty-step]") : null;
    if (pqtyStep && plusQtySheet) {
      var stepInput = plusQtySheet.querySelector("[data-pqty-grams]");
      if (stepInput) {
        var delta = Number(pqtyStep.getAttribute("data-pqty-step") || "0");
        var curG = parsePqtyGrams(stepInput.value);
        var nextG = (isFinite(curG) ? curG : 0) + delta;
        if (nextG < 1) nextG = 1;
        if (nextG > 5000) nextG = 5000;
        stepInput.value = formatPqtyNum(nextG);
        updatePlusQtyPreview();
      }
      return;
    }
    var pqtyChip = evt.target.closest ? evt.target.closest("[data-pqty-chip]") : null;
    if (pqtyChip && plusQtySheet) {
      var chipInput = plusQtySheet.querySelector("[data-pqty-grams]");
      if (chipInput) {
        chipInput.value = pqtyChip.getAttribute("data-pqty-chip") || "100";
        updatePlusQtyPreview();
      }
      return;
    }
    var pqtyMeal = evt.target.closest ? evt.target.closest("[data-pqty-meal]") : null;
    if (pqtyMeal && plusQtySheet) {
      var mRoot = plusQtySheet.querySelector("[data-pqty-root]");
      var mKey = pqtyMeal.getAttribute("data-pqty-meal") || "";
      var mLabel = pqtyMeal.getAttribute("data-pqty-meal-label") || pqtyMeal.textContent || "";
      if (mRoot && mKey) {
        mRoot.setAttribute("data-meal", mKey);
        mRoot.setAttribute("data-meal-label", mLabel);
        mRoot.querySelectorAll("[data-pqty-meal]").forEach(function (btn) {
          var on = btn === pqtyMeal;
          btn.classList.toggle("is-on", on);
          btn.setAttribute("aria-checked", on ? "true" : "false");
        });
        var okBtn = mRoot.querySelector("[data-pqty-submit]");
        var dateLabel = mRoot.getAttribute("data-date-label") || "";
        if (okBtn) okBtn.textContent = dateLabel ? ("添加到 " + dateLabel + " " + mLabel) : ("添加到" + mLabel);
      }
      return;
    }
    var pqtyRemove = evt.target.closest ? evt.target.closest("[data-pqty-remove]") : null;
    if (pqtyRemove && plusQtySheet) {
      removeMultiEntry(pqtyRemove);
      return;
    }
    var pqtyAgain = evt.target.closest ? evt.target.closest("[data-pqty-again]") : null;
    if (pqtyAgain && plusQtySheet) {
      leaveQtyEditMode();
      return;
    }
    var pqtySubmit = evt.target.closest ? evt.target.closest("[data-pqty-submit]") : null;
    if (pqtySubmit && plusQtySheet && plusQtySheet.querySelector("[data-pqty-root][data-edit-entry]")) {
      saveMultiEdit(pqtySubmit);
      return;
    }
    if (pqtySubmit && plusQtySheet) {
      if (plusBusy) return;
      var sRoot = plusQtySheet.querySelector("[data-pqty-root]");
      var sInput = sRoot && sRoot.querySelector("[data-pqty-grams]");
      var sFoodId = sRoot ? sRoot.getAttribute("data-food-id") : "";
      var sMeal = sRoot ? sRoot.getAttribute("data-meal") : "";
      var sDate = (sRoot && sRoot.getAttribute("data-date")) || plusTargetDate || getAppToday();
      var sGrams = parsePqtyGrams(sInput ? sInput.value : "");
      if (!isFinite(sGrams) || sGrams < 1 || sGrams > 5000) {
        showToast("克数必须在 1 到 5000 之间");
        if (sInput) sInput.focus();
        return;
      }
      plusBusy = true;
      pqtySubmit.disabled = true;
      var addBody = new URLSearchParams({
        food_id: String(sFoodId),
        grams: formatPqtyNum(sGrams),
        meal: String(sMeal),
        date: String(sDate),
      });
      fetch("/diary/recent-add", {
        method: "POST",
        body: addBody,
        credentials: "same-origin",
      }).then(function (resp) {
        return resp.json().catch(function () { return {}; }).then(function (data) {
          return { ok: resp.ok, data: data };
        });
      }).then(function (res) {
        if (!res.ok || !res.data || !res.data.ok) {
          showToast((res.data && res.data.detail) || "添加失败，请稍后重试。");
          return;
        }
        var msg = res.data.message || "已添加";
        var entryId = res.data.entry_id || null;
        var addedDate = res.data.date || sDate;
        var mctx = multiAddContext();
        if (mctx && entryId) {
          onMultiAdded(mctx, res.data, String(sFoodId), addedDate, msg);
          return;
        }
        var cur = normPathname(window.location.pathname);
        var ctxEl = document.querySelector("[data-ctx-date]");
        var curDate = ctxEl ? (ctxEl.getAttribute("data-ctx-date") || "") : "";
        if (cur === "/diary" && (!curDate || curDate === addedDate) && window.htmx) {
          closeBottomSheets([plusQtyCtrl, plusCtrl, diaryAddCtrl], function () {
            window.htmx.ajax("GET", "/diary/day?date=" + encodeURIComponent(addedDate), {
              target: "#diary-day",
              swap: "outerHTML",
            });
            showUndoAddToast(msg, entryId);
          });
          return;
        }
        if ((cur === "/" || cur === "/diary") && (!curDate || curDate === addedDate)) {
          queueToast({ message: msg, tone: "info", undoEntryId: entryId });
          closeBottomSheets([plusQtyCtrl, plusCtrl, diaryAddCtrl], function () { window.location.reload(); });
          return;
        }
        closeBottomSheets([plusQtyCtrl, plusCtrl, diaryAddCtrl], function () {
          showUndoAddToast(msg, entryId);
        });
      }).catch(function () {
        showToast("无法连接服务器，请稍后重试。");
      }).finally(function () {
        plusBusy = false;
        pqtySubmit.disabled = false;
      });
    }
  });

  function isDiaryDaySwap(evt, diaryDay) {
    var detail = evt && evt.detail;
    var nodes = [detail && detail.target, detail && detail.elt];
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      if (!node) continue;
      if (node === diaryDay || node.id === "diary-day") return true;
      if (typeof node.contains === "function" && node.contains(diaryDay)) return true;
    }
    return false;
  }

  document.addEventListener("htmx:afterSettle", function (evt) {
    applyAppCopy(document);
    initExqForms(document);
    var diaryDay = document.getElementById("diary-day");
    if (diaryDay && isDiaryDaySwap(evt, diaryDay)) {
      restoreSavedAddTab(false);
    }
    if (!diaryDay || !isMobileWidth() || !isDiaryDaySwap(evt, diaryDay)) return;
    if (diaryDay.getAttribute("data-keep-add-open") === "1") {
      openDiaryAddSheet(null, !diaryAddCtrl.isPushed(), true);
      var qc = document.getElementById("quick-confirm");
      if (qc && !qc.querySelector("[data-photo-thumb]")) qc.scrollIntoView({ behavior: "smooth", block: "nearest" });
      return;
    }
    if (diaryAddCtrl.isPushed() || document.body.classList.contains("diary-add-open")) {
      diaryAddCtrl.close(false);
    }
    var addedToast = diaryDay.getAttribute("data-added-toast");
    if (addedToast) showToast(addedToast, { tone: "info" });
  });

  document.addEventListener("keydown", function (evt) {
    if (evt.key !== "Escape") return;
    var top = topOpenSheet();
    if (top) {
      evt.preventDefault();
      top.close(false);
    }
  });

  window.addEventListener("popstate", function () {
    if (multiBackPending) {
      var doneFn = multiBackPending;
      multiBackPending = null;
      doneFn();
      return;
    }
    for (var i = bottomSheets.length - 1; i >= 0; i--) {
      if (bottomSheets[i]._handlePopState()) return;
    }
    var top = topOpenSheet();
    if (top) {
      top.close(true);
    }
  });

  // ---------- 手机首页：AI 未读小红点（访问 AI 页后记录已读 ID） ----------
  (function initAiUnreadDot() {
    var KEY = "fitlog_ai_seen_id";
    var cur = normPathname(window.location.pathname);
    try {
      var seen = Number(window.localStorage.getItem(KEY) || "0");
      if (cur === "/ai") {
        var maxId = seen;
        var body = document.getElementById("ai-body");
        if (body) {
          var sel = Number(body.getAttribute("data-selected-id") || "0");
          if (sel > maxId) maxId = sel;
        }
        document.querySelectorAll('#ai-body a[href*="/ai?"], #ai-body a[href*="id="]').forEach(function (a) {
          var m = /[?&]id=(\d+)/.exec(a.getAttribute("href") || "");
          if (m && Number(m[1]) > maxId) maxId = Number(m[1]);
        });
        if (maxId > seen) window.localStorage.setItem(KEY, String(maxId));
      } else {
        document.querySelectorAll("[data-ai-dot]").forEach(function (dot) {
          var id = Number(dot.getAttribute("data-ai-dot") || "0");
          if (id && seen >= id) dot.hidden = true;
        });
      }
    } catch (e) { /* 忽略 */ }
  })();

  // ---------- 手机首页 / 手机饮食页 / 手机运动页：周条左右滑动切周 ----------
  (function initWeekSwipe() {
    var sx = 0, sy = 0, tracking = false, swipeEl = null;
    var mxWeekDir = "";
    var mxWeekBusy = false;

    function triggerMxWeekSwap(url, dir) {
      if (!url || !window.htmx || mxWeekBusy) return;
      mxWeekBusy = true;
      mxWeekDir = dir || "";
      var p = window.htmx.ajax("GET", url, { target: "#mx-week", swap: "outerHTML" });
      if (p && typeof p.then === "function") {
        p.then(function () { mxWeekBusy = false; }, function () { mxWeekBusy = false; mxWeekDir = ""; });
      } else {
        setTimeout(function () { mxWeekBusy = false; }, 300);
      }
    }

    document.addEventListener("click", function (evt) {
      var arrow = evt.target && evt.target.closest ? evt.target.closest("#mx-week .mx-w-arrow") : null;
      if (!arrow || arrow.disabled) return;
      mxWeekDir = arrow.getAttribute("aria-label") === "上一周" ? "prev" : "next";
    }, true);

    document.addEventListener("htmx:afterSwap", function (evt) {
      if (!mxWeekDir) return;
      var path = (evt.detail && evt.detail.pathInfo && evt.detail.pathInfo.requestPath) || "";
      if (path.indexOf("/exercise/week") !== 0) return;
      var el = document.getElementById("mx-week");
      if (!el) return;
      var cls = mxWeekDir === "prev" ? "is-anim-prev" : "is-anim-next";
      mxWeekDir = "";
      el.classList.remove("is-anim-prev", "is-anim-next");
      el.classList.add(cls);
      setTimeout(function () { el.classList.remove(cls); }, 180);
    });

    // 月历左右滑动换月（手机）：复用月份标题里 ‹ › 的局部替换地址（data-swipe-prev / data-swipe-next）。
    // 只在月份标题和日期格上识别；换月后把月历卡恢复到原来在屏幕上的位置，不跳到顶部。
    var monthPending = null;
    var monthBusy = false;

    function triggerMonthSwap(card, url, dir) {
      var target = card.getAttribute("data-swipe-target");
      if (!url || !target || !window.htmx || monthBusy) return;
      monthBusy = true;
      monthPending = { top: card.getBoundingClientRect().top, dir: dir, fixed: false };
      var p = window.htmx.ajax("GET", url, { target: target, swap: "outerHTML" });
      var done = function (failed) {
        monthBusy = false;
        if (failed) monthPending = null;
      };
      if (p && typeof p.then === "function") p.then(function () { done(false); }, function () { done(true); });
      else setTimeout(function () { done(false); }, 400);
    }

    // 把新月历卡恢复到换月前在屏幕上的位置；刚换完和 settle 之后（图表、折叠块可能又改了上方高度）各校正一次
    function fixMonthTop(oldTop) {
      var card = document.querySelector("[data-swipe-month]");
      if (!card) return;
      var delta = card.getBoundingClientRect().top - oldTop;
      if (Math.abs(delta) > 1) window.scrollBy(0, delta);
    }

    document.addEventListener("htmx:afterSwap", function () {
      if (!monthPending || monthPending.fixed) return;
      monthPending.fixed = true;
      fixMonthTop(monthPending.top);
    });

    document.addEventListener("htmx:afterSettle", function () {
      if (!monthPending || !monthPending.fixed) return;
      var dir = monthPending.dir;
      var oldTop = monthPending.top;
      monthPending = null;
      fixMonthTop(oldTop);
      window.requestAnimationFrame(function () { fixMonthTop(oldTop); });
      setTimeout(function () { fixMonthTop(oldTop); }, 150);
      var card = document.querySelector("[data-swipe-month]");
      if (!card) return;
      var cls = dir === "prev" ? "is-swipe-prev" : "is-swipe-next";
      card.classList.remove("is-swipe-prev", "is-swipe-next");
      card.classList.add(cls);
      setTimeout(function () { card.classList.remove(cls); }, 180);
    });

    document.addEventListener("touchstart", function (evt) {
      if (!evt.touches || evt.touches.length !== 1) return;
      var t = evt.target && evt.target.closest ? evt.target.closest(".page-home .week-strip, .page-diary .md-week, .page-exercise .mx-week") : null;
      if (!t && evt.target && evt.target.closest && isMobileWidth()) {
        t = evt.target.closest("[data-swipe-month] .month-head, [data-swipe-month] .month-grid, [data-swipe-month] .pcal, [data-swipe-month] .plans-cal-top");
      }
      if (!t) return;
      swipeEl = t;
      sx = evt.touches[0].clientX;
      sy = evt.touches[0].clientY;
      tracking = true;
    }, { passive: true });
    document.addEventListener("touchend", function (evt) {
      if (!tracking || !swipeEl || !evt.changedTouches || !evt.changedTouches.length) return;
      tracking = false;
      var el = swipeEl;
      swipeEl = null;
      var dx = evt.changedTouches[0].clientX - sx;
      var dy = evt.changedTouches[0].clientY - sy;
      if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
      var monthCard = el.closest ? el.closest("[data-swipe-month]") : null;
      if (monthCard) {
        var monthUrl = monthCard.getAttribute(dx > 0 ? "data-swipe-prev" : "data-swipe-next");
        if (monthUrl) triggerMonthSwap(monthCard, monthUrl, dx > 0 ? "prev" : "next");
        return;
      }
      if (el.classList.contains("mx-week")) {
        var mxUrl = dx > 0 ? el.getAttribute("data-prev-week") : el.getAttribute("data-next-week");
        if (mxUrl) triggerMxWeekSwap(mxUrl, dx > 0 ? "prev" : "next");
        return;
      }
      if (el.classList.contains("md-week")) {
        var url = dx > 0 ? el.getAttribute("data-prev-week") : el.getAttribute("data-next-week");
        if (url) window.location.href = url;
        return;
      }
      var selector = dx > 0 ? 'a.week-arrow[aria-label="上一周"]' : 'a.week-arrow[aria-label="下一周"]';
      var link = el.querySelector(selector);
      if (link && link.href) window.location.href = link.href;
    }, { passive: true });
  })();

  // ---------- 语音快捷录入：切换标签 + 聚焦并唤醒安卓 WebView 软键盘 ----------
  function activateQuickTab(mode) {
    var card = document.getElementById("diary-add");
    if (!card || !mode) return;
    card.querySelectorAll("[data-quick-tab]").forEach(function (b) {
      b.setAttribute("aria-selected", b.getAttribute("data-quick-tab") === mode ? "true" : "false");
    });
    card.querySelectorAll("[data-quick-panel]").forEach(function (p) {
      p.hidden = p.getAttribute("data-quick-panel") !== mode;
    });
  }

  function focusQuickVoice() {
    var ta = document.getElementById("quick-text");
    if (!ta) return;
    ta.focus();
    try {
      var len = ta.value.length;
      ta.setSelectionRange(len, len);
    } catch (e) { /* 忽略 */ }
    if (window.FitlogApp && typeof window.FitlogApp.showKeyboard === "function") {
      try { window.FitlogApp.showKeyboard(); } catch (e) { /* 忽略 */ }
    }
  }

  // ---------- 拍标签识别：首次提示、前端压缩（长边 1280 / EXIF 方向）、上传与 60s 超时 ----------
  var LABEL_TIP_KEY = "fitlog_label_tip_seen";
  var LABEL_MAX_DIM = 1280;
  var LABEL_JPEG_QUALITY = 0.85;
  var LABEL_TIMEOUT_MS = 60000;
  var labelScanBusy = false;
  var labelScanCtx = { from: "", meal: "", date: "", trigger: null };

  function isLlmReady() {
    return Boolean(document.body && document.body.getAttribute("data-llm-ready") === "1");
  }

  function getLabelFileInput() { return document.getElementById("label-scan-file"); }
  function getLabelTipDialog() { return document.getElementById("label-tip-dialog"); }
  function getLabelBusyOverlay() { return document.getElementById("label-scan-busy"); }

  function setLabelScanBusy(busy) {
    labelScanBusy = busy;
    var overlay = getLabelBusyOverlay();
    if (overlay) overlay.hidden = !busy;
    document.querySelectorAll("[data-label-scan]").forEach(function (btn) {
      btn.disabled = busy;
    });
  }

  function labelTipKey() {
    return labelScanCtx.from === "diary" ? "fitlog_photo_tip_seen" : LABEL_TIP_KEY;
  }

  function openLabelTipDialog(unconfigured) {
    var dlg = getLabelTipDialog();
    if (!dlg) return;
    var titleEl = dlg.querySelector("[data-label-tip-title]");
    var msgEl = dlg.querySelector("[data-label-tip-msg]");
    var okBtn = dlg.querySelector("[data-label-tip-ok]");
    var setLink = dlg.querySelector("[data-label-tip-settings]");
    var diary = labelScanCtx.from === "diary";
    dlg.querySelector("[data-photo-tip]").hidden = !diary || unconfigured;
    msgEl.hidden = diary && !unconfigured;
    if (unconfigured) {
      if (titleEl) titleEl.textContent = "请先配置 AI 模型";
      if (msgEl) msgEl.textContent = (diary ? "拍照" : "拍标签") + "需要支持识图的 AI 模型（例如 DeepSeek 等多模态模型），请先在 设置 → AI 里配置。";
      if (okBtn) okBtn.hidden = true;
      if (setLink) setLink.hidden = false;
    } else {
      if (titleEl) titleEl.textContent = diary ? "拍照记录" : "拍营养成分表";
      if (msgEl) msgEl.textContent = "拍标签需要支持识图的 AI 模型（例如 DeepSeek 等多模态模型），在 设置 → AI 里配置。";
      if (okBtn) okBtn.hidden = false;
      if (setLink) setLink.hidden = true;
    }
    showDialog(dlg);
  }

  function openLabelFilePicker() {
    var input = getLabelFileInput();
    if (!input) return;
    input.value = "";
    input.click();
  }

  function loadImageViaTag(file) {
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        URL.revokeObjectURL(url);
        resolve({ source: img, width: img.naturalWidth || img.width, height: img.naturalHeight || img.height, close: null });
      };
      img.onerror = function () {
        URL.revokeObjectURL(url);
        reject(new Error("无法读取图片"));
      };
      img.src = url;
    });
  }

  function decodeLabelImage(file) {
    if (typeof window.createImageBitmap === "function") {
      return window.createImageBitmap(file, { imageOrientation: "from-image" }).then(function (bmp) {
        return { source: bmp, width: bmp.width, height: bmp.height, close: function () { if (bmp.close) bmp.close(); } };
      }).catch(function () {
        return loadImageViaTag(file);
      });
    }
    return loadImageViaTag(file);
  }

  function compressLabelImage(file) {
    return decodeLabelImage(file).then(function (imgInfo) {
      try {
        var w = imgInfo.width || 0;
        var h = imgInfo.height || 0;
        if (!w || !h) return file;
        var scale = Math.max(w, h) > LABEL_MAX_DIM ? (LABEL_MAX_DIM / Math.max(w, h)) : 1;
        var tw = Math.max(1, Math.round(w * scale));
        var th = Math.max(1, Math.round(h * scale));
        var canvas = document.createElement("canvas");
        canvas.width = tw;
        canvas.height = th;
        var ctx = canvas.getContext("2d");
        if (!ctx) return file;
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(0, 0, tw, th);
        ctx.drawImage(imgInfo.source, 0, 0, tw, th);
        return new Promise(function (resolve) {
          canvas.toBlob(function (blob) {
            resolve(blob || file);
          }, "image/jpeg", LABEL_JPEG_QUALITY);
        });
      } finally {
        if (imgInfo.close) imgInfo.close();
      }
    }).catch(function () {
      return file;
    });
  }

  var PHOTO_KEY = "fitlog.diaryPhoto";
  function clearPhoto() {
    try { sessionStorage.removeItem(PHOTO_KEY); } catch (e) { /* 禁用存储 */ }
  }

  function readPhoto() {
    try { return JSON.parse(sessionStorage.getItem(PHOTO_KEY)); } catch (e) { return null; }
  }

  function cachePhoto(blob) {
    clearPhoto();
    return new Promise(function (resolve) {
      var reader = new FileReader();
      reader.onloadend = function () {
        try {
          if (reader.result) sessionStorage.setItem(PHOTO_KEY, JSON.stringify({
            url: reader.result, text: labelScanCtx.text, date: labelScanCtx.date, meal: labelScanCtx.meal
          }));
        } catch (e) { /* 配额不足时仍可确认 */ }
        resolve(blob);
      };
      reader.readAsDataURL(blob);
    });
  }

  function updatePhotoTotals() {
    var total = document.querySelector("[data-photo-total]");
    if (!total) return;
    var sum = [0, 0, 0, 0];
    function macros(a) {
      function fmt(n) { return Math.round(n * 10) / 10; }
      return Math.round(a[0]) + " kcal · 蛋白 " + fmt(a[1]) + " · 脂肪 " + fmt(a[2]) + " · 碳水 " + fmt(a[3]);
    }
    document.querySelectorAll("[data-photo-item]").forEach(function (row) {
      var choice = row.querySelector("input[type=radio][name$='-food_id']:checked");
      var food = choice && choice.value !== "new" ? choice : null;
      var per = ["kcal", "protein", "fat", "carbs"].map(function (key) {
        var field = row.querySelector("input[name$='-" + key + "']");
        return Number(food ? food.dataset[key] : field ? field.value : row.dataset[key]) || 0;
      });
      var grams = Math.max(0, Number(row.querySelector("input[name$='-grams']").value));
      var values = per.map(function (v) { return v * grams / 100; });
      if (row.querySelector(".quick-include input").checked) {
        values.forEach(function (v, i) { sum[i] += v; });
      }
      var origin = row.querySelector("[data-photo-origin]");
      if (origin) {
        origin.hidden = !!food;
        row.querySelector("[data-photo-per]").textContent = food ? "食物库：" + food.dataset.label : "每 100 g " + macros(per);
      }
      var result = row.querySelector("[data-photo-result]");
      if (!origin && !food && row.querySelector(".quick-choices")) {
        result.textContent = "选定后计入合计";
        return;
      }
      if (result) result.textContent = "→ " + (origin && !food ? Math.round(values[0]) + " kcal" : macros(values));
    });
    total.textContent = "合计约 " + macros(sum);
  }

  function initPhoto() {
    var retry = document.querySelector("[data-photo-retry]");
    if (!retry) return;
    updatePhotoTotals();
    var photo = readPhoto();
    retry.hidden = !photo;
    var thumb = document.querySelector("[data-photo-thumb]");
    if (thumb && photo) {
      thumb.src = photo.url;
      thumb.hidden = false;
    }
  }

  document.addEventListener("input", function (evt) {
    if (evt.target.closest("[data-photo-item]")) updatePhotoTotals();
  });
  document.addEventListener("htmx:afterSwap", function (evt) {
    var day = document.getElementById("diary-day");
    if (!day || !isDiaryDaySwap(evt, day)) return;
    if (day.querySelector("[data-photo-thumb]")) initPhoto();
    else clearPhoto();
  });
  document.addEventListener("fitlog:main-swapped", initPhoto);
  initPhoto();

  function retryPhoto(photo, force) {
    labelScanCtx = { from: "diary", date: photo.date, meal: photo.meal, text: photo.text,
                     trigger: document.querySelector("[data-scan-url]") };
    fetch(photo.url).then(function (resp) { return resp.blob(); })
      .then(function (blob) { uploadLabelFile(blob, force); })
      .catch(function () { showToast("无法读取照片，请重新拍摄。"); });
  }

  document.addEventListener("click", function (evt) {
    var retry = evt.target.closest("[data-photo-retry]");
    if (!retry) return;
    evt.preventDefault();
    var photo = readPhoto();
    if (!photo || labelScanBusy) return;
    if (retry.dataset.photoRetry === "meal") {
      // 先回当天，再复用饮食页的提交和抽屉初始化。一次性标记避免刷新重复识别。
      try {
        sessionStorage.setItem("fitlog.retryMeal", document.querySelector("[name=label_meal]").value);
        location.replace(retry.href);
      } catch (e) { showToast("请回饮食页重新拍摄。"); }
    } else {
      photo.meal = document.querySelector("#quick-confirm [name=meal]").value;
      retryPhoto(photo, "label");
    }
  });

  if (document.getElementById("diary-day")) {
    var retryMeal;
    try {
      retryMeal = sessionStorage.getItem("fitlog.retryMeal");
      sessionStorage.removeItem("fitlog.retryMeal");
    } catch (e) { /* 禁用存储 */ }
    var lastPhoto = readPhoto();
    if (retryMeal && lastPhoto && lastPhoto.date === document.getElementById("diary-day").dataset.ctxDate) {
      lastPhoto.meal = retryMeal;
      retryPhoto(lastPhoto, "meal");
    } else clearPhoto();
  } else if (!document.querySelector("[data-photo-retry]")) {
    clearPhoto();
  }

  function uploadLabelFile(file, force) {
    if (!file || labelScanBusy) return;
    setLabelScanBusy(true);
    var controller = typeof AbortController === "function" ? new AbortController() : null;
    var timedOut = false;
    var timer = setTimeout(function () {
      timedOut = true;
      if (controller) controller.abort();
    }, LABEL_TIMEOUT_MS);

    var diary = labelScanCtx.from === "diary";
    var compressed = force ? Promise.resolve(file) : compressLabelImage(file);
    compressed.then(function (blob) {
      if (blob.size > 4 * 1024 * 1024) {
        throw new Error("图片压缩后仍超过 4 MB，请换一张清晰度适中的照片重试。");
      }
      return diary && !force ? cachePhoto(blob) : blob;
    }).then(function (blob) {
      var fd = new FormData();
      var uploadName = blob.type === "image/png" ? "label.png" : (blob.type === "image/webp" ? "label.webp" : "label.jpg");
      fd.append("image", blob, uploadName);
      if (labelScanCtx.meal) fd.append("meal", labelScanCtx.meal);
      if (labelScanCtx.from) fd.append("from", labelScanCtx.from);
      if (labelScanCtx.date) fd.append("date", labelScanCtx.date);
      if (diary) fd.append("text", labelScanCtx.text);
      if (force) fd.append("force", force);
      return fetch(diary ? labelScanCtx.trigger.dataset.scanUrl : "/foods/label/scan", {
        method: "POST",
        body: fd,
        headers: { "X-Requested-With": "fetch", "Accept": "application/json" },
        credentials: "same-origin",
        signal: controller ? controller.signal : undefined,
      });
    }).then(function (resp) {
      if (diary && resp.ok && !resp.redirected && (resp.headers.get("content-type") || "").includes("text/html")) {
        return resp.text().then(function (html) { return { html: html }; });
      }
      return resp.json().catch(function () { return {}; }).then(function (data) {
        return { ok: resp.ok, status: resp.status, data: data };
      });
    }).then(function (res) {
      clearTimeout(timer);
      if (res.html) {
        setLabelScanBusy(false);
        window.htmx.swap("#diary-day", res.html, { swapStyle: "outerHTML", settleDelay: 20 });
        return;
      }
      if (res.ok && res.data && res.data.ok && res.data.redirect) {
        var targetUrl = res.data.redirect;
        if (diaryAddCtrl.isOpen()) {
          diaryAddCtrl._silentlyReset();
          window.location.replace(targetUrl);
          return;
        }
        window.location.href = targetUrl;
        return;
      }
      setLabelScanBusy(false);
      var msg = (res.data && res.data.error) || ("识别失败（HTTP " + res.status + "），请重试。");
      showToast(msg);
    }).catch(function (err) {
      clearTimeout(timer);
      setLabelScanBusy(false);
      if (timedOut || (err && err.name === "AbortError")) {
        showToast("识别超时（超过 60 秒），请检查网络或换个角度重试。");
      } else if (err && err.message && err.message.indexOf("4 MB") >= 0) {
        showToast(err.message);
      } else {
        showToast("无法连接服务器或识别失败，请稍后重试。");
      }
    });
  }

  document.addEventListener("click", function (evt) {
    var scanBtn = evt.target.closest ? evt.target.closest("[data-label-scan]") : null;
    if (scanBtn) {
      if (labelScanBusy) return;
      var from = scanBtn.getAttribute("data-scan-from") || "";
      var meal = scanBtn.getAttribute("data-scan-meal") || "";
      var scanDate = "";
      if (from === "diary") {
        var sel = document.querySelector("#diary-add [data-meal-sync]");
        if (sel && sel.value) meal = sel.value;
        var dEl = document.getElementById("diary-day");
        scanDate = (dEl && dEl.getAttribute("data-ctx-date")) || "";
        if (!scanDate) {
          var dInp = document.querySelector('#diary-add input[name="date"]');
          if (dInp && dInp.value) scanDate = dInp.value;
        }
      }
      labelScanCtx = { from: from, meal: meal, date: scanDate, trigger: scanBtn,
                       text: from === "diary" ? document.getElementById("quick-text").value : "" };
      if (!isLlmReady()) {
        openLabelTipDialog(true);
        return;
      }
      var seen = false;
      try { seen = window.localStorage.getItem(labelTipKey()) === "1"; } catch (e) { seen = false; }
      if (!seen) {
        openLabelTipDialog(false);
        return;
      }
      openLabelFilePicker();
      return;
    }
    var tipOk = evt.target.closest ? evt.target.closest("[data-label-tip-ok]") : null;
    if (tipOk) {
      try { window.localStorage.setItem(labelTipKey(), "1"); } catch (e) { /* 忽略 */ }
      closeDialog(getLabelTipDialog());
      openLabelFilePicker();
      return;
    }
    var tipCancel = evt.target.closest ? evt.target.closest("[data-label-tip-cancel]") : null;
    if (tipCancel) {
      closeDialog(getLabelTipDialog());
      return;
    }
    var tipSettings = evt.target.closest ? evt.target.closest("[data-label-tip-settings]") : null;
    if (tipSettings) {
      closeDialog(getLabelTipDialog());
      var href = tipSettings.getAttribute("href");
      if (diaryAddCtrl.isOpen()) {
        diaryAddCtrl.navigateOut(href, evt);
      }
      return;
    }
    if (evt.target && evt.target.id === "label-tip-dialog") {
      closeDialog(evt.target);
    }
  });

  var labelFileEl = getLabelFileInput();
  if (labelFileEl) {
    labelFileEl.addEventListener("change", function () {
      var file = labelFileEl.files && labelFileEl.files[0];
      labelFileEl.value = "";
      if (file) uploadLabelFile(file);
    });
  }

  // ---------- 抽屉快捷跳转聚焦：手机 /diary?add=<meal> 弹添加抽屉；电脑滚到添加区；/weight?focus=weight 聚焦体重输入 ----------
  (function initQuickFocus() {
    var params = new URLSearchParams(window.location.search);
    var cur = normPathname(window.location.pathname);
    if (cur === "/diary" && params.get("add")) {
      var addMeal = params.get("add");
      var reqTab = params.get("tab") || "";
      var wantFocus = params.get("focus") === "1";
      if (isMobileWidth() && getDiaryAddSheet()) {
        // 先清掉地址栏里的 add/tab/focus 参数，再压入抽屉历史，避免刷新或返回重复弹出
        params.delete("add");
        params.delete("tab");
        params.delete("focus");
        var qs = params.toString();
        var cleanUrl = window.location.pathname + (qs ? "?" + qs : "") + window.location.hash;
        try { window.history.replaceState(null, "", cleanUrl); } catch (e) { /* 忽略 */ }
        openDiaryAddSheet(addMeal, true, reqTab === "quick" || reqTab === "one");
        if (reqTab === "quick" || reqTab === "one") activateQuickTab(reqTab);
        if (wantFocus) setTimeout(focusQuickVoice, 80);
      } else {
        var addBox = document.getElementById("diary-add");
        if (addBox) {
          if (reqTab === "quick" || reqTab === "one") activateQuickTab(reqTab);
          else restoreSavedAddTab(false);
          addBox.scrollIntoView({ behavior: "smooth", block: "center" });
          if (wantFocus) focusQuickVoice();
          else {
            var ta = document.getElementById("quick-text");
            if (ta) ta.focus();
          }
        }
      }
    } else if (cur === "/diary") {
      var directTab = params.get("tab") || "";
      if (directTab === "quick" || directTab === "one") activateQuickTab(directTab);
      else restoreSavedAddTab(false);
    } else if (cur === "/weight" && params.get("focus") === "weight") {
      var input = document.querySelector('form.weight-form input[name="weight_kg"]');
      if (input) {
        input.scrollIntoView({ behavior: "smooth", block: "center" });
        input.focus();
      }
    }
  })();

  // ---------- 整页表单无新增历史提交：<form method="post" data-replace-history> ----------
  // 监听在 window 冒泡阶段，保证晚于 document 上所有校验 / 确认处理器（如 data-confirm、workout 时长确认）执行。
  function buildFormData(form, submitter) {
    var fd;
    if (submitter) {
      try {
        fd = new FormData(form, submitter);
      } catch (e) {
        fd = new FormData(form);
        if (submitter.name) fd.append(submitter.name, submitter.value || "");
      }
    } else {
      fd = new FormData(form);
    }
    return fd;
  }

  function swapMainFromHtml(html, keepScroll) {
    var parser = new DOMParser();
    var doc = parser.parseFromString(html, "text/html");
    var newMain = doc.querySelector("main.container") || doc.querySelector("main");
    var curMain = document.querySelector("main.container") || document.querySelector("main");
    if (!newMain || !curMain) return false;
    if (doc.title) document.title = doc.title;
    curMain.innerHTML = newMain.innerHTML;
    if (window.htmx && typeof window.htmx.process === "function") {
      window.htmx.process(curMain);
    }
    initQuickDay();
    initExqForms(curMain);
    applyAppCopy(curMain);
    syncCategorizeCount();
    openAutoDialogs();
    if (localTabs()) showLocalTab(currentLocalTab(), false);
    document.dispatchEvent(new CustomEvent("fitlog:main-swapped", { detail: { main: curMain } }));
    if (!keepScroll) window.scrollTo(0, 0);
    return true;
  }

  // ---------- 原地切换：<a data-keep-scroll>（任务 061） ----------
  // 首页趋势的「7 天 / 30 天 / 90 天 / 全部」：只换页面内容，不整页刷新、不跳回顶部；
  // 地址栏用 replaceState 跟着变（返回键不会一格格退回每个范围）。取不到就退回普通跳转。
  document.addEventListener("click", function (evt) {
    var a = evt.target.closest ? evt.target.closest("a[data-keep-scroll]") : null;
    if (!a || evt.defaultPrevented || evt.button !== 0 || evt.metaKey || evt.ctrlKey || evt.shiftKey || evt.altKey) return;
    var url = a.getAttribute("href");
    if (!url) return;
    evt.preventDefault();
    var y = window.scrollY;
    fetch(url, { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.text(); })
      .then(function (html) {
        if (!swapMainFromHtml(html, true)) { location.href = url; return; }
        history.replaceState(history.state, "", url);
        window.scrollTo(0, y);
      })
      .catch(function () { location.href = url; });
  });

  function navigateReplace(url) {
    saveReplaceRef(url);
    try {
      var nextUrl = new URL(url, window.location.href);
      var curUrl = new URL(window.location.href);
      // 目标与当前地址仅 hash 相同或变化时，location.replace 会被浏览器当成同文档锚点导航而不刷新
      if (nextUrl.origin === curUrl.origin && nextUrl.pathname === curUrl.pathname && nextUrl.search === curUrl.search && nextUrl.hash) {
        if (nextUrl.hash !== curUrl.hash) {
          try { window.history.replaceState(null, "", nextUrl.href); } catch (e) { /* 忽略 */ }
        }
        window.location.reload();
        return;
      }
    } catch (e) { /* 回退到直接 replace */ }
    window.location.replace(url);
  }

  window.addEventListener("submit", function (evt) {
    if (evt.defaultPrevented) return;
    var form = evt.target;
    if (!form || form.tagName !== "FORM" || !form.hasAttribute("data-replace-history")) return;
    evt.preventDefault();
    if (form.dataset.submitting === "1") return;

    var submitter = evt.submitter || null;
    var action = (submitter && submitter.hasAttribute("formaction") ? submitter.getAttribute("formaction") : form.getAttribute("action")) || window.location.href;
    var method = ((submitter && submitter.hasAttribute("formmethod") ? submitter.getAttribute("formmethod") : form.getAttribute("method")) || "POST").toUpperCase();
    var enctype = (submitter && submitter.hasAttribute("formenctype") ? submitter.getAttribute("formenctype") : form.getAttribute("enctype")) || "application/x-www-form-urlencoded";

    var fd = buildFormData(form, submitter);
    var useMultipart = enctype.toLowerCase() === "multipart/form-data" || Boolean(form.querySelector('input[type="file"]'));
    var body;
    if (useMultipart) {
      body = fd;
    } else {
      var params = new URLSearchParams();
      fd.forEach(function (val, key) {
        if (typeof val === "string") params.append(key, val);
      });
      body = params;
    }

    form.dataset.submitting = "1";
    var disabledBtns = [];
    form.querySelectorAll('button[type="submit"], button:not([type]), input[type="submit"]').forEach(function (btn) {
      if (!btn.disabled) {
        btn.disabled = true;
        disabledBtns.push(btn);
      }
    });
    if (submitter && !submitter.disabled) {
      submitter.disabled = true;
      disabledBtns.push(submitter);
    }
    if (submitter) submitter.setAttribute("aria-busy", "true");

    function restoreButtons() {
      delete form.dataset.submitting;
      disabledBtns.forEach(function (btn) { btn.disabled = false; });
      if (submitter) submitter.removeAttribute("aria-busy");
    }

    fetch(action, {
      method: method,
      body: body,
      credentials: "same-origin",
      headers: { "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8" },
      redirect: "follow",
    }).then(function (resp) {
      if (resp.redirected) {
        navigateReplace(resp.url);
        return;
      }
      var ct = (resp.headers.get("content-type") || "").toLowerCase();
      if (resp.status < 500 && ct.indexOf("text/html") >= 0) {
        return resp.text().then(function (html) {
          if (!swapMainFromHtml(html)) {
            restoreButtons();
            showToast("页面更新失败，请刷新后重试。");
          }
        });
      }
      restoreButtons();
      if (resp.status === 403) showToast("请求被拒绝（403）。请刷新页面后重试。");
      else showToast("操作失败（HTTP " + resp.status + "）。请稍后重试。");
    }).catch(function () {
      restoreButtons();
      showToast("无法连接服务器，请检查网络或确认热量账本正在运行。");
    });
  });

  // ---------- A6：通用底部选择抽屉（手机端替换 data-sheet-select 原生下拉，亦供 A1「全部运动」复用） ----------
  var sheetSelectState = null;
  var lastSheetSelectOpenAt = 0;

  function ensureSheetSelectDialog() {
    var dlg = document.getElementById("sheet-select-dialog");
    if (dlg) return dlg;
    dlg = document.createElement("dialog");
    dlg.id = "sheet-select-dialog";
    dlg.className = "ssel-dialog";
    dlg.setAttribute("aria-labelledby", "ssel-title");
    dlg.innerHTML =
      '<div class="ssel-inner">' +
        '<div class="ssel-grab" aria-hidden="true"></div>' +
        '<div class="ssel-head">' +
          '<h3 id="ssel-title" class="ssel-title" data-ssel-title>请选择</h3>' +
          '<button type="button" class="ssel-close" data-ssel-close aria-label="关闭">✕</button>' +
        '</div>' +
        '<div class="ssel-search-wrap" data-ssel-search-wrap hidden>' +
          '<input type="search" class="ssel-search" data-ssel-search placeholder="搜索选项…" autocomplete="off" aria-label="搜索选项">' +
        '</div>' +
        '<div class="ssel-list" role="listbox" data-ssel-list></div>' +
      '</div>';
    document.body.appendChild(dlg);
    return dlg;
  }

  function syncSheetSelectMaxHeight() {
    var dlg = document.getElementById("sheet-select-dialog");
    if (!dlg) return;
    var vv = window.visualViewport;
    var h = (vv && vv.height) ? vv.height : window.innerHeight;
    if (h > 0) {
      var pad = isMobileWidth() ? 16 : 64;
      dlg.style.setProperty("--ssel-max-h", Math.max(240, Math.floor(h - pad)) + "px");
    }
  }

  var sheetSelectCtrl = createBottomSheet({
    name: "sheet-select",
    nested: true,
    isOpen: function () {
      var dlg = document.getElementById("sheet-select-dialog");
      return Boolean(dlg && dlg.open);
    },
    showDom: function () {
      var dlg = ensureSheetSelectDialog();
      syncSheetSelectMaxHeight();
      if (!dlg.open) {
        if (typeof dlg.showModal === "function") dlg.showModal();
        else dlg.setAttribute("open", "");
      }
      document.body.classList.add("ssel-open");
    },
    hideDom: function () {
      var dlg = document.getElementById("sheet-select-dialog");
      if (dlg && dlg.open) closeDialog(dlg);
      document.body.classList.remove("ssel-open");
    },
  });

  function renderSheetSelectOptions(filterText) {
    var dlg = document.getElementById("sheet-select-dialog");
    if (!dlg || !sheetSelectState) return;
    var listEl = dlg.querySelector("[data-ssel-list]");
    if (!listEl) return;
    var q = String(filterText || "").trim().toLowerCase();
    var opts = sheetSelectState.options || [];
    var curVal = sheetSelectState.value;
    listEl.innerHTML = "";
    var shown = 0;
    opts.forEach(function (item) {
      var hay = (item.label + " " + (item.sub || "")).toLowerCase();
      if (q && hay.indexOf(q) < 0) return;
      shown += 1;
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ssel-opt" + (item.value === curVal ? " is-selected" : "");
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", item.value === curVal ? "true" : "false");
      btn.setAttribute("data-ssel-val", item.value);
      if (item.disabled) btn.disabled = true;

      var txt = document.createElement("span");
      txt.className = "ssel-opt-txt";
      txt.textContent = item.label;
      btn.appendChild(txt);

      if (item.sub) {
        var sub = document.createElement("span");
        sub.className = "ssel-opt-sub";
        sub.textContent = item.sub;
        btn.appendChild(sub);
      }

      if (item.value === curVal) {
        var chk = document.createElement("span");
        chk.className = "ssel-opt-chk";
        chk.setAttribute("aria-hidden", "true");
        chk.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7"/></svg>';
        btn.appendChild(chk);
      }
      listEl.appendChild(btn);
    });
    if (shown === 0) {
      var empty = document.createElement("div");
      empty.className = "ssel-empty";
      empty.textContent = "没有匹配项";
      listEl.appendChild(empty);
    }
  }

  function openSheetSelect(opts) {
    if (!opts) return;
    var dlg = ensureSheetSelectDialog();
    var options = opts.options || [];
    var searchable = typeof opts.searchable === "boolean" ? opts.searchable : options.length > 10;
    sheetSelectState = {
      options: options,
      value: opts.value != null ? String(opts.value) : "",
      onSelect: typeof opts.onSelect === "function" ? opts.onSelect : null,
    };
    var titleEl = dlg.querySelector("[data-ssel-title]");
    if (titleEl) titleEl.textContent = opts.title || "请选择";
    var searchWrap = dlg.querySelector("[data-ssel-search-wrap]");
    var searchInput = dlg.querySelector("[data-ssel-search]");
    if (searchWrap) searchWrap.hidden = !searchable;
    if (searchInput) {
      searchInput.value = "";
      searchInput.placeholder = opts.searchPlaceholder || "搜索选项…";
    }
    renderSheetSelectOptions("");
    sheetSelectCtrl.open(isMobileWidth());
    var selectedBtn = dlg.querySelector(".ssel-opt.is-selected");
    if (selectedBtn && typeof selectedBtn.scrollIntoView === "function") {
      try { selectedBtn.scrollIntoView({ block: "nearest" }); } catch (e) { /* 忽略 */ }
    }
  }

  function inferSelectTitle(sel) {
    var explicit = sel.getAttribute("data-sheet-title");
    if (explicit) return explicit;
    var aria = sel.getAttribute("aria-label");
    if (aria) return aria;
    var label = sel.closest && sel.closest("label");
    if (label) {
      for (var i = 0; i < label.childNodes.length; i++) {
        var node = label.childNodes[i];
        if (node.nodeType === 3) {
          var t = node.textContent.trim();
          if (t) return t;
        }
      }
    }
    return "请选择";
  }

  function openSheetForSelect(sel) {
    if (!sel || sel.disabled) return;
    var options = [];
    for (var i = 0; i < sel.options.length; i++) {
      var o = sel.options[i];
      if (o.disabled && o.value === "") continue;
      options.push({
        value: o.value,
        label: o.textContent.trim(),
        disabled: o.disabled,
      });
    }
    openSheetSelect({
      title: inferSelectTitle(sel),
      options: options,
      value: sel.value,
      searchable: options.length > 10,
      onSelect: function (val) {
        var changed = sel.value !== val;
        sel.value = val;
        if (changed) {
          sel.dispatchEvent(new Event("input", { bubbles: true }));
          sel.dispatchEvent(new Event("change", { bubbles: true }));
        }
      },
    });
  }

  document.addEventListener("mousedown", function (evt) {
    if (!isMobileWidth() || evt.button !== 0) return;
    var sel = evt.target && evt.target.closest ? evt.target.closest("select[data-sheet-select]") : null;
    if (!sel || sel.disabled) return;
    evt.preventDefault();
    lastSheetSelectOpenAt = Date.now();
    openSheetForSelect(sel);
  });

  document.addEventListener("click", function (evt) {
    var dlg = document.getElementById("sheet-select-dialog");
    if (dlg && evt.target === dlg) {
      sheetSelectCtrl.close(false);
      return;
    }
    var closeBtn = evt.target.closest && evt.target.closest("[data-ssel-close]");
    if (closeBtn) {
      sheetSelectCtrl.close(false);
      return;
    }
    var optBtn = evt.target.closest && evt.target.closest(".ssel-opt[data-ssel-val]");
    if (optBtn && !optBtn.disabled && sheetSelectState) {
      var val = optBtn.getAttribute("data-ssel-val") || "";
      var matched = null;
      (sheetSelectState.options || []).forEach(function (item) {
        if (item.value === val) matched = item;
      });
      var cb = sheetSelectState.onSelect;
      sheetSelectCtrl.close(false);
      if (cb) cb(val, matched);
      return;
    }
    if (!isMobileWidth()) return;
    var sel = evt.target && evt.target.closest ? evt.target.closest("select[data-sheet-select]") : null;
    if (!sel || sel.disabled) return;
    evt.preventDefault();
    if (!sheetSelectCtrl.isOpen() && Date.now() - lastSheetSelectOpenAt > 250) {
      lastSheetSelectOpenAt = Date.now();
      openSheetForSelect(sel);
    }
  });

  document.addEventListener("keydown", function (evt) {
    if (!isMobileWidth()) return;
    var sel = evt.target;
    if (!sel || sel.tagName !== "SELECT" || !sel.hasAttribute("data-sheet-select") || sel.disabled) return;
    if (evt.key === "Enter" || evt.key === " " || evt.key === "ArrowDown") {
      evt.preventDefault();
      openSheetForSelect(sel);
    }
  });

  document.addEventListener("input", function (evt) {
    if (evt.target && evt.target.hasAttribute && evt.target.hasAttribute("data-ssel-search")) {
      renderSheetSelectOptions(evt.target.value);
    }
  });

  document.addEventListener("cancel", function (evt) {
    if (evt.target && evt.target.id === "sheet-select-dialog") {
      evt.preventDefault();
      sheetSelectCtrl.close(false);
    }
  }, true);

  // ---------- A1：运动快速添加（芯片、时长快捷、预计消耗、动态按钮文字、「全部」抽屉） ----------
  function fmtTrimNum(n) {
    if (!isFinite(n)) return "";
    var r = Math.round(n * 10) / 10;
    return String(r);
  }

  // 统一的时长写法（和服务端的 dur 过滤器同一个规则）：30 分钟 / 1 小时 / 1 小时 30 分；compact：30min / 1h / 1h30
  function fmtDur(minutes, compact) {
    var m = Math.round(Number(minutes));
    if (!isFinite(m) || m <= 0) return "";
    var h = Math.floor(m / 60);
    var r = m % 60;
    if (compact) return m < 60 ? (m + "min") : (r ? (h + "h" + (r < 10 ? "0" + r : r)) : (h + "h"));
    if (m < 60) return m + " 分钟";
    return r ? (h + " 小时 " + r + " 分") : (h + " 小时");
  }

  function updateExqForm(form) {
    if (!form) return;
    var sel = form.querySelector("[data-exq-select]");
    var minInput = form.querySelector("[data-exq-minutes]");
    var kcalInput = form.querySelector("[data-exq-kcal]");
    var nameInput = form.querySelector("[data-exq-name]");
    var estEl = form.querySelector("[data-exq-est]");
    var estText = estEl ? (estEl.querySelector("[data-exq-est-text]") || estEl) : null;
    var estInfo = estEl ? estEl.querySelector("[data-exq-est-info]") : null;
    var estTip = form.querySelector("[data-exq-est-tip]");
    var submitBtn = form.querySelector("[data-exq-submit]");
    var actKey = sel ? sel.value : "";
    var opt = sel && sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex] : null;
    var shortName = (opt && opt.getAttribute("data-short")) || "";
    var metVal = Number((opt && opt.getAttribute("data-met")) || "0");
    var weightKg = Number(form.getAttribute("data-weight-kg") || "70");
    if (!isFinite(weightKg) || weightKg <= 0) weightKg = 70;

    var minRaw = minInput ? minInput.value.trim() : "";
    var minVal = minRaw ? Number(minRaw) : NaN;
    var hasMin = isFinite(minVal) && minVal > 0;

    var kcalRaw = kcalInput ? kcalInput.value.trim() : "";
    var kcalVal = kcalRaw ? Number(kcalRaw) : NaN;
    var hasKcal = isFinite(kcalVal) && kcalVal > 0;

    form.querySelectorAll("[data-exq-act]").forEach(function (chip) {
      var on = chip.getAttribute("data-exq-act") === actKey;
      chip.classList.toggle("is-on", on);
      chip.setAttribute("aria-checked", on ? "true" : "false");
    });

    form.querySelectorAll("[data-exq-min]").forEach(function (chip) {
      var cm = Number(chip.getAttribute("data-exq-min"));
      chip.classList.toggle("is-on", hasMin && isFinite(cm) && Math.abs(minVal - cm) < 0.05);
    });

    if (nameInput) {
      nameInput.placeholder = shortName ? ("默认「" + shortName + "」") : "默认「运动」";
    }

    if (estEl) {
      estEl.classList.remove("is-active", "is-watch");
      // 主界面只写中文结果，MET 和计算式放进旁边的 ⓘ（任务 057）
      var showInfo = false;
      if (hasKcal) {
        estText.textContent = "按你填的 " + Math.round(kcalVal) + " kcal";
        estEl.classList.add("is-watch");
      } else if (actKey && metVal > 0 && hasMin) {
        var estKcal = Math.round(metVal * weightKg * minVal / 60);
        estText.textContent = "预计消耗 " + estKcal + " kcal";
        estEl.classList.add("is-active");
        showInfo = true;
        if (estTip) {
          estTip.textContent = "按运动强度估算：MET " + fmtTrimNum(metVal) + " × " + fmtTrimNum(weightKg) + " kg × " + fmtTrimNum(minVal) +
            " 分钟 ÷ 60 = " + estKcal + " kcal。MET 是这项运动的强度系数，数字越大越费力。";
        }
      } else if (actKey && metVal > 0) {
        estText.textContent = "填时长可估算消耗";
      } else {
        estText.textContent = "选运动或填消耗";
      }
      if (estInfo) {
        estInfo.hidden = !showInfo;
        if (!showInfo) {
          estInfo.setAttribute("aria-expanded", "false");
          estInfo.classList.remove("is-open");
          if (estTip) { estTip.hidden = true; estTip.setAttribute("data-info-open", "false"); }
        }
      }
    }

    if (submitBtn) {
      if (actKey && shortName && hasMin) {
        submitBtn.textContent = "添加 " + shortName + " " + fmtDur(minVal);
      } else if (actKey && shortName && hasKcal) {
        submitBtn.textContent = "添加 " + shortName + " " + Math.round(kcalVal) + " kcal";
      } else if (actKey && shortName) {
        submitBtn.textContent = "添加 " + shortName;
      } else if (hasKcal) {
        submitBtn.textContent = "添加 " + Math.round(kcalVal) + " kcal";
      } else {
        submitBtn.textContent = "添加";
      }
    }
  }

  function initExqForms(root) {
    (root || document).querySelectorAll("[data-exq-form]").forEach(updateExqForm);
  }

  document.addEventListener("click", function (evt) {
    var actChip = evt.target.closest && evt.target.closest("[data-exq-act]");
    if (actChip) {
      var form = actChip.closest("[data-exq-form]");
      var sel = form && form.querySelector("[data-exq-select]");
      if (sel) {
        sel.value = actChip.getAttribute("data-exq-act") || "";
        updateExqForm(form);
      }
      return;
    }
    var minChip = evt.target.closest && evt.target.closest("[data-exq-min]");
    if (minChip) {
      var mForm = minChip.closest("[data-exq-form]");
      var minInput = mForm && mForm.querySelector("[data-exq-minutes]");
      if (minInput) {
        minInput.value = minChip.getAttribute("data-exq-min") || "";
        clearFieldInvalid(minInput);
        updateExqForm(mForm);
      }
      return;
    }
    var allBtn = evt.target.closest && evt.target.closest("[data-exq-all]");
    if (allBtn) {
      var aForm = allBtn.closest("[data-exq-form]");
      var aSel = aForm && aForm.querySelector("[data-exq-select]");
      if (!aSel) return;
      var items = [];
      for (var i = 0; i < aSel.options.length; i++) {
        var o = aSel.options[i];
        items.push({
          value: o.value,
          label: o.textContent.trim(),
          short: o.getAttribute("data-short") || "",
          met: o.getAttribute("data-met") || "",
        });
      }
      openSheetSelect({
        title: "选择运动类型",
        searchPlaceholder: "搜索运动，如「游泳」「跑步」…",
        options: items,
        value: aSel.value,
        searchable: true,
        onSelect: function (val, item) {
          aSel.value = val;
          if (val) {
            var chipsBox = aForm.querySelector("[data-exq-chips]");
            if (chipsBox) {
              var existing = chipsBox.querySelector('[data-exq-act="' + val.replace(/"/g, '\\"') + '"]');
              if (!existing) {
                var oldTemp = chipsBox.querySelector("[data-exq-temp]");
                if (oldTemp) oldTemp.remove();
                var btn = document.createElement("button");
                btn.type = "button";
                btn.className = "exq-chip is-on";
                btn.setAttribute("role", "radio");
                btn.setAttribute("aria-checked", "true");
                btn.setAttribute("data-exq-act", val);
                btn.setAttribute("data-exq-short", (item && item.short) || val);
                btn.setAttribute("data-exq-met", (item && item.met) || "");
                btn.setAttribute("data-exq-temp", "1");
                btn.textContent = (item && item.short) || (item && item.label) || val;
                chipsBox.insertBefore(btn, chipsBox.firstChild);
              }
            }
          }
          updateExqForm(aForm);
        },
      });
    }
  });

  document.addEventListener("input", function (evt) {
    var t = evt.target;
    if (!t || !t.hasAttribute) return;
    if (t.hasAttribute("data-exq-minutes") || t.hasAttribute("data-exq-kcal")) {
      updateExqForm(t.closest("[data-exq-form]"));
    }
  });

  initExqForms(document);

  // ---------- A4：首页计划圆环直接打卡与撤销 ----------
  function replaceHomePlansFromHtml(html) {
    var parser = new DOMParser();
    var doc = parser.parseFromString(html, "text/html");
    ["home-plans-mobile", "home-plans-desktop", "home-water-mobile", "water-card"].forEach(function (id) {
      var nextEl = doc.getElementById(id);
      var curEl = document.getElementById(id);
      if (nextEl && curEl) {
        curEl.outerHTML = nextEl.outerHTML;
      }
    });
  }

  function postHomePlanOp(url, bodyParams) {
    var opts = { method: "POST", credentials: "same-origin" };
    if (bodyParams) opts.body = bodyParams;
    return fetch(url, opts).then(function (resp) {
      if (!resp.ok) {
        return resp.json().catch(function () { return {}; }).then(function (data) {
          throw new Error((data && data.detail) || "操作失败");
        });
      }
      return resp.text();
    });
  }

  document.addEventListener("click", function (evt) {
    var btn = evt.target.closest && evt.target.closest("[data-home-plan-tap]");
    if (!btn) return;
    var state = btn.getAttribute("data-plan-state") || "";
    var isToday = btn.getAttribute("data-is-today") === "1";
    if (state === "rest") {
      showToast(isToday ? "今天休息" : "这天休息", { tone: "info" });
      return;
    }
    if (state === "done") {
      showToast(isToday ? "今天已完成" : "这天已完成", { tone: "info" });
      return;
    }
    if (btn.dataset.busy === "1") return;
    btn.dataset.busy = "1";
    btn.disabled = true;

    var tapUrl = btn.getAttribute("data-tap-url") || "";
    var undoUrl = btn.getAttribute("data-undo-url") || "";
    var planDate = btn.getAttribute("data-plan-date") || "";
    var kind = btn.getAttribute("data-plan-kind") || "count";
    var amount = btn.getAttribute("data-plan-amount") || "300";
    var tapBody = isToday ? null : new URLSearchParams({ date: planDate, op: "add" });

    postHomePlanOp(tapUrl, tapBody).then(function (html) {
      replaceHomePlansFromHtml(html);
      var msg = kind === "water" ? ("+" + amount + " ml") : "已打卡";
      showToast(msg, {
        tone: "info",
        duration: 6000,
        actionLabel: "撤销",
        onAction: function (uBtn) {
          if (uBtn) uBtn.disabled = true;
          clearTimeout(toastTimer);
          var undoBody = isToday ? null : new URLSearchParams({ date: planDate, op: "undo" });
          postHomePlanOp(undoUrl, undoBody).then(function (uHtml) {
            replaceHomePlansFromHtml(uHtml);
            showToast("已撤销", { tone: "info" });
          }).catch(function (err) {
            showToast((err && err.message) || "撤销失败");
          });
        },
      });
    }).catch(function (err) {
      delete btn.dataset.busy;
      btn.disabled = false;
      showToast((err && err.message) || "打卡失败，请稍后重试。");
    });
  });

  // ---------- 任务 057 A19：体重日详情「修改」——把这一行就地变成输入框（预填原值）+ 保存 ----------
  document.addEventListener("click", function (evt) {
    var openBtn = evt.target.closest ? evt.target.closest("[data-weight-edit-open]") : null;
    var cancelBtn = evt.target.closest ? evt.target.closest("[data-weight-edit-cancel]") : null;
    var btn = openBtn || cancelBtn;
    if (!btn) return;
    var line = btn.closest("[data-weight-line]");
    if (!line) return;
    var editing = Boolean(openBtn);
    line.querySelectorAll(".day-line-view").forEach(function (el) { el.hidden = editing; });
    var form = line.querySelector(".day-line-edit");
    if (form) form.hidden = !editing;
    if (editing) {
      var input = line.querySelector("[data-weight-edit-input]");
      if (input) { input.focus(); input.select(); }
    }
  });

  // ---------- 任务 057 A17：计划页饮水行点「＋ N ml」后的底部撤销条（不再常驻灰色「撤销」按钮） ----------
  document.addEventListener("htmx:afterRequest", function (evt) {
    var el = evt.detail && evt.detail.elt;
    if (!el || !el.hasAttribute || !el.hasAttribute("data-undo-toast-url")) return;
    if (!evt.detail.successful) return;
    var undoUrl = el.getAttribute("data-undo-toast-url");
    showToast(el.getAttribute("data-undo-toast-msg") || "已记录", {
      tone: "info",
      duration: 6000,
      actionLabel: "撤销",
      onAction: function (uBtn) {
        if (uBtn) uBtn.disabled = true;
        clearTimeout(toastTimer);
        if (!window.htmx) return;
        var p = window.htmx.ajax("POST", undoUrl, { target: "#plans-today", swap: "outerHTML" });
        if (p && p.then) p.then(function () { showToast("已撤销", { tone: "info" }); });
        else showToast("已撤销", { tone: "info" });
      },
    });
  });

  // ---------- 任务 056 B1：设置 → 通用 → 日期「一天从几点开始」（选完立即保存） ----------
  document.addEventListener("change", function (evt) {
    var sel = evt.target && evt.target.closest ? evt.target.closest("select[data-day-start]") : null;
    if (!sel) return;
    var hour = sel.value;
    fetch("/settings/day-start", {
      method: "POST",
      body: new URLSearchParams({ hour: hour }),
      credentials: "same-origin",
    }).then(function (resp) {
      if (!resp.ok) throw new Error("http " + resp.status);
      return resp.json();
    }).then(function (data) {
      sel.setAttribute("data-saved", String(data.hour));
      document.body.setAttribute("data-day-start", String(data.hour));
      // 分界时间变了，「今天」可能跟着变：以服务端为准更新，页面其他地方下次打开就是新的
      if (data.today) document.body.setAttribute("data-today", data.today);
      showToast("已保存", { tone: "info" });
    }).catch(function () {
      var prev = sel.getAttribute("data-saved");
      if (prev != null) sel.value = prev;
      showToast("没保存上，请稍后重试。");
    });
  });
  (function () {
    var sel = document.querySelector("select[data-day-start]");
    if (sel) sel.setAttribute("data-saved", sel.value);
  })();

  // ---------- 任务 056 A1：过夜后页面的「今天」自动更新 ----------
  // 页面上的「今天」是服务端打开页面时定下的（body[data-today]）。回到前台、从缓存恢复、
  // 获得焦点和页面可见时每 5 分钟，都向 /today 问一次：变了就整页刷新（URL 参数保留，所看的日期不丢）；
  // 页面上有没保存的内容（带 data-dirty="1" 的表单、记录训练页）时不强制刷新，只在顶部提示。
  // data-dirty：表单里一输入就置 1，提交（或 HTMX 请求完成）后清掉；058 的草稿功能也会复用。
  var DAY_CHECK_MIN_GAP_MS = 5 * 1000;
  var DAY_CHECK_INTERVAL_MS = 5 * 60 * 1000;
  var dayCheckBusy = false;
  var dayCheckLastAt = 0;

  function markFormDirty(evt) {
    var t = evt.target;
    if (!t || !t.closest) return;
    if (t.closest("[data-no-dirty]")) return;
    if (t.tagName === "INPUT" && (t.type === "search" || t.type === "hidden" || t.type === "file")) return;
    var form = t.closest("form");
    if (!form) return;
    var method = (form.getAttribute("method") || "").toLowerCase();
    if (method === "get" || form.getAttribute("role") === "search") return;
    form.setAttribute("data-dirty", "1");
  }
  document.addEventListener("input", markFormDirty);
  document.addEventListener("change", markFormDirty);
  function clearFormDirty(evt) {
    var t = evt.target;
    var form = t && t.closest ? (t.tagName === "FORM" ? t : t.closest("form")) : null;
    // 记录训练页的 htmx 请求只是边填边算（预览），不是保存：不清「有未保存内容」标记（任务 058）
    if (form && form.id === "workout-form" && evt.type !== "submit") return;
    if (form) form.removeAttribute("data-dirty");
  }
  document.addEventListener("submit", clearFormDirty);
  document.addEventListener("htmx:afterRequest", function (evt) {
    if (evt.detail && evt.detail.successful) clearFormDirty(evt);
  });

  function pageHasUnsavedEdits() {
    if (document.querySelector('form[data-dirty="1"]')) return true;
    // 记录训练页：一次训练要填很久，不能被自动刷新冲掉
    return normPathname(window.location.pathname).indexOf("/exercise/workout/") === 0;
  }

  function showNewDayBanner(newDay) {
    var bar = document.getElementById("newday-banner");
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "newday-banner";
      bar.className = "newday-banner";
      bar.setAttribute("role", "status");
      var txt = document.createElement("span");
      txt.className = "newday-msg";
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "newday-btn";
      btn.textContent = "刷新";
      btn.addEventListener("click", function () { window.location.reload(); });
      bar.appendChild(txt);
      bar.appendChild(btn);
      document.body.appendChild(bar);
    }
    bar.querySelector(".newday-msg").textContent = "已经是新的一天（" + formatShortDate(newDay) + "），保存后刷新";
    bar.hidden = false;
  }

  function fitlogCheckDay(force) {
    if (document.body && document.body.classList.contains("page-welcome")) return;
    if (dayCheckBusy) return;
    var now = Date.now();
    if (!force && now - dayCheckLastAt < DAY_CHECK_MIN_GAP_MS) return;
    var current = document.body && document.body.getAttribute("data-today");
    if (!current) return;
    dayCheckBusy = true;
    dayCheckLastAt = now;
    fetch("/today", { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } })
      .then(function (resp) { return resp.ok ? resp.json() : null; })
      .then(function (data) {
        var fresh = data && data.today;
        if (!fresh || !/^\d{4}-\d{2}-\d{2}$/.test(fresh) || fresh === current) return;
        if (pageHasUnsavedEdits()) {
          showNewDayBanner(fresh);
          return;
        }
        // 防止服务端和页面对「今天」长期不一致时反复刷新：同一天 10 秒内只刷一次
        try {
          var last = window.sessionStorage.getItem("fitlog-day-reload") || "";
          var parts = last.split("|");
          if (parts[0] === fresh && now - Number(parts[1] || 0) < 10000) return;
          window.sessionStorage.setItem("fitlog-day-reload", fresh + "|" + now);
        } catch (e) { /* 存不了就算了 */ }
        window.location.reload();
      })
      .catch(function () { /* 断网、登录过期等：下次再查 */ })
      .then(function () { dayCheckBusy = false; });
  }
  window.fitlogCheckDay = function () { fitlogCheckDay(true); };
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState !== "visible") return;
    syncAutoDiaryMeal(currentDefaultMeal());
    fitlogCheckDay(false);
  });
  window.addEventListener("pageshow", function () { fitlogCheckDay(false); });
  window.addEventListener("focus", function () { fitlogCheckDay(false); });
  setInterval(function () {
    if (document.visibilityState === "visible") fitlogCheckDay(false);
  }, DAY_CHECK_INTERVAL_MS);

  // ---------- B1：APP 内如实文案替换 ----------
  function applyAppCopy(root) {
    if (!window.FitlogApp) return;
    (root || document).querySelectorAll("[data-app-text]").forEach(function (el) {
      var txt = el.getAttribute("data-app-text");
      if (txt) el.textContent = txt;
    });
  }
  applyAppCopy(document);

  // ---------- 任务 058 B2：连续添加食物（饮食页添加抽屉 / ＋ 面板的常用和收藏） ----------
  // 加完只关填克数抽屉；刚加的那一行显示「✓ 100 g」；顶部汇总条「本次已加 N 样 · X kcal · 完成」。
  // 再点已加的那一行：改这份 / 撤掉 / 再加一份。每样都已经保存，关掉抽屉不会丢。
  var multiAdd = null;   // { ctx, entries: [{entryId, foodId, grams, kcal, name}], date }

  function resetMultiAdd(ctx) {
    multiAdd = { ctx: ctx, entries: [], date: "" };
    renderMultiAdd();
  }

  function multiAddContext() {
    if (diaryAddCtrl && diaryAddCtrl.isOpen && diaryAddCtrl.isOpen() && isMobileWidth()) return "diary";
    if (plusCtrl && plusCtrl.isOpen && plusCtrl.isOpen()) return "plus";
    return "";
  }

  function multiEntriesFor(foodId) {
    if (!multiAdd) return [];
    return multiAdd.entries.filter(function (e) { return e.foodId === String(foodId); });
  }

  function multiRoot(ctx) {
    if (ctx === "plus") return plusSheet;
    return getDiaryAddSheet();
  }

  function ensureMultiBar(ctx) {
    var root = multiRoot(ctx);
    if (!root) return null;
    var bar = root.querySelector("[data-ma-bar]");
    if (bar) return bar;
    bar = document.createElement("div");
    bar.className = "ma-bar";
    bar.setAttribute("data-ma-bar", "");
    bar.hidden = true;
    bar.innerHTML = '<span class="ma-text" data-ma-text></span><button type="button" class="ma-done" data-ma-done>完成</button>';
    var host = ctx === "plus" ? document.getElementById("plus-quick-list") : root.querySelector("#diary-add");
    if (!host || !host.parentNode) return null;
    host.parentNode.insertBefore(bar, host);
    return bar;
  }

  function renderMultiAdd() {
    ["diary", "plus"].forEach(function (ctx) {
      var root = multiRoot(ctx);
      if (!root) return;
      var active = multiAdd && multiAdd.ctx === ctx && multiAdd.entries.length > 0;
      var bar = active ? ensureMultiBar(ctx) : root.querySelector("[data-ma-bar]");
      if (bar) {
        bar.hidden = !active;
        if (active) {
          var kcal = multiAdd.entries.reduce(function (sum, e) { return sum + (Number(e.kcal) || 0); }, 0);
          var text = bar.querySelector("[data-ma-text]");
          if (text) text.textContent = "本次已加 " + multiAdd.entries.length + " 样 · " + Math.round(kcal) + " kcal";
        }
      }
      var selector = ctx === "plus" ? "[data-recent-add]" : ".picker-results .pick";
      root.querySelectorAll(selector).forEach(function (el) {
        var id = el.getAttribute(ctx === "plus" ? "data-recent-add" : "data-id");
        var list = multiAdd && multiAdd.ctx === ctx ? multiEntriesFor(id) : [];
        el.classList.toggle("is-added", list.length > 0);
        var badge = el.querySelector("[data-ma-badge]");
        if (!list.length) { if (badge) badge.remove(); return; }
        if (!badge) {
          badge = document.createElement("span");
          badge.className = "ma-badge";
          badge.setAttribute("data-ma-badge", "");
          el.appendChild(badge);
        }
        var last = list[list.length - 1];
        badge.textContent = "✓ " + (list.length > 1 ? (list.length + " 份") : (fmtGrams(last.grams) + " g"));
      });
    });
  }

  function fmtGrams(g) {
    var n = Math.round(Number(g) * 10) / 10;
    return String(n);
  }

  // 饮食页：抽屉开着，只换掉后面的总数和餐次列表，不碰抽屉本身
  function refreshDiaryBehind(date) {
    var day = document.getElementById("diary-day");
    if (!day) return;
    var url = "/diary/day" + (date ? "?date=" + encodeURIComponent(date) : "");
    fetch(url, { credentials: "same-origin" }).then(function (r) {
      if (!r.ok) throw new Error("http " + r.status);
      return r.text();
    }).then(function (html) {
      var tpl = document.createElement("template");
      tpl.innerHTML = html;
      var fresh = tpl.content.querySelector("#diary-day");
      if (!fresh) return;
      [".md-top", ".md-week", ".md-sum", ".diary-meals", ".md-meals", ".diary-side > .summary", ".md-sodium"].forEach(function (sel) {
        var oldEl = day.querySelector(sel);
        var newEl = fresh.querySelector(sel);
        if (oldEl && newEl) {
          oldEl.replaceWith(newEl);
          if (window.htmx) window.htmx.process(newEl);
        }
      });
    }).catch(function () { /* 刷新失败不影响已经保存的记录 */ });
  }

  function refocusDiarySearch(focusOnly) {
    var sheet = getDiaryAddSheet();
    var search = sheet && sheet.querySelector("#diary-add form.add-entry .picker-search");
    if (!search) return;
    if (focusOnly) {
      if (document.activeElement !== search && !search.value) {
        try { search.focus({ preventScroll: true }); } catch (e) { search.focus(); }
      }
      return;
    }
    search.value = "";
    var picker = search.closest(".food-picker");
    if (picker) {
      var val = picker.querySelector(".picker-value");
      if (val) val.value = "";
    }
    try { search.focus({ preventScroll: true }); } catch (e) { search.focus(); }
    if (window.FitlogApp && typeof window.FitlogApp.showKeyboard === "function") window.FitlogApp.showKeyboard();
  }

  function onMultiAdded(ctx, data, foodId, date, msg) {
    if (!multiAdd || multiAdd.ctx !== ctx) resetMultiAdd(ctx);
    multiAdd.date = date;
    multiAdd.entries.push({
      entryId: String(data.entry_id), foodId: String(data.food_id || foodId), grams: Number(data.grams) || 0,
      kcal: Number(data.kcal) || 0, name: data.food_name || "",
    });
    plusQtyCtrl.close(false);
    renderMultiAdd();
    showUndoAddToast(msg, data.entry_id);
    if (ctx === "diary") {
      refreshDiaryBehind(date);
      refocusDiarySearch();
      setTimeout(function () { refocusDiarySearch(true); }, 320);   // 填克数抽屉关闭动画结束后焦点可能被还给别处，再聚焦一次
    }
  }

  function forgetMultiEntry(entryId) {
    if (!multiAdd || !multiAdd.entries.length) return false;
    var before = multiAdd.entries.length;
    multiAdd.entries = multiAdd.entries.filter(function (e) { return e.entryId !== String(entryId); });
    if (multiAdd.entries.length === before) return false;
    renderMultiAdd();
    if (multiAdd.ctx === "diary") refreshDiaryBehind(multiAdd.date);
    return true;
  }

  function openMultiEdit(ctx, foodId, opts) {
    if (multiAddContext() !== ctx) return false;
    var list = multiEntriesFor(foodId);
    if (!list.length) return false;
    var last = list[list.length - 1];
    openPlusQtySheet(foodId, { date: opts.date || multiAdd.date, meal: opts.meal || "", edit: last });
    return true;
  }

  function applyQtyEditMode(edit) {
    var root = plusQtySheet && plusQtySheet.querySelector("[data-pqty-root]");
    if (!root) return;
    root.setAttribute("data-edit-entry", edit.entryId);
    root.setAttribute("data-edit-kcal100", edit.grams ? String(edit.kcal / edit.grams * 100) : "0");
    var input = root.querySelector("[data-pqty-grams]");
    if (input) input.value = fmtGrams(edit.grams);
    var ok = root.querySelector("[data-pqty-submit]");
    if (ok) {
      ok.setAttribute("data-add-label", ok.textContent);
      ok.textContent = "保存修改";
      var row = document.createElement("div");
      row.className = "pqty-edit-acts";
      row.setAttribute("data-pqty-edit-acts", "");
      row.innerHTML = '<button type="button" class="pqty-remove" data-pqty-remove>撤掉</button>' +
        '<button type="button" class="pqty-again" data-pqty-again>再加一份</button>';
      ok.parentNode.insertBefore(row, ok);
    }
  }

  function leaveQtyEditMode() {
    var root = plusQtySheet && plusQtySheet.querySelector("[data-pqty-root]");
    if (!root) return;
    root.removeAttribute("data-edit-entry");
    var acts = root.querySelector("[data-pqty-edit-acts]");
    if (acts) acts.remove();
    var ok = root.querySelector("[data-pqty-submit]");
    if (ok && ok.getAttribute("data-add-label")) ok.textContent = ok.getAttribute("data-add-label");
  }

  function saveMultiEdit(btn) {
    var root = plusQtySheet.querySelector("[data-pqty-root]");
    var entryId = root.getAttribute("data-edit-entry");
    var input = root.querySelector("[data-pqty-grams]");
    var grams = parsePqtyGrams(input ? input.value : "");
    if (!isFinite(grams) || grams < 1 || grams > 5000) {
      showToast("克数必须在 1 到 5000 之间");
      return;
    }
    btn.disabled = true;
    fetch("/diary/entries/" + encodeURIComponent(entryId), {
      method: "POST", body: new URLSearchParams({ grams: formatPqtyNum(grams) }), credentials: "same-origin",
    }).then(function (r) {
      if (!r.ok) throw new Error("http " + r.status);
      var kcal100 = Number(root.getAttribute("data-edit-kcal100")) || 0;
      (multiAdd ? multiAdd.entries : []).forEach(function (e) {
        if (e.entryId === entryId) { e.grams = grams; e.kcal = kcal100 * grams / 100; }
      });
      plusQtyCtrl.close(false);
      renderMultiAdd();
      showToast("已改成 " + fmtGrams(grams) + " g", { tone: "info" });
      if (multiAdd && multiAdd.ctx === "diary") refreshDiaryBehind(multiAdd.date);
    }).catch(function () {
      showToast("保存失败，请稍后重试。");
    }).finally(function () { btn.disabled = false; });
  }

  function removeMultiEntry(btn) {
    var root = plusQtySheet.querySelector("[data-pqty-root]");
    var entryId = root && root.getAttribute("data-edit-entry");
    if (!entryId) return;
    btn.disabled = true;
    fetch("/diary/entries/" + encodeURIComponent(entryId) + "/delete", { method: "POST", credentials: "same-origin" })
      .then(function (r) {
        if (!r.ok && r.status !== 404) throw new Error("http " + r.status);
        plusQtyCtrl.close(false);
        forgetMultiEntry(entryId);
        showToast("已撤掉", { tone: "info" });
      })
      .catch(function () { showToast("撤掉失败，请稍后重试。"); })
      .finally(function () { btn.disabled = false; });
  }

  function onMultiSheetClosed(ctx) {
    if (!multiAdd || multiAdd.ctx !== ctx) return;
    var had = multiAdd.entries.length > 0;
    var date = multiAdd.date;
    multiAdd = null;
    renderMultiAdd();
    if (!had || ctx !== "plus") return;
    // ＋ 面板里连续加过：关面板时刷新一次（首页、饮食页）
    var cur = normPathname(window.location.pathname);
    if (cur === "/") {
      try { window.sessionStorage.setItem("fitlog_restore_scroll", String(window.scrollY || 0)); } catch (e) { /* 忽略 */ }
      setTimeout(function () { window.location.reload(); }, 350);   // 等关抽屉的 history.back 走完
    } else if (cur === "/diary") {
      var dayEl = document.getElementById("diary-day");
      var pageDate = dayEl ? dayEl.getAttribute("data-ctx-date") : "";
      if (window.htmx && (!pageDate || pageDate === date)) {
        window.htmx.ajax("GET", "/diary/day?date=" + encodeURIComponent(date), { target: "#diary-day", swap: "outerHTML" });
      }
    }
  }

  document.addEventListener("click", function (evt) {
    var done = evt.target.closest ? evt.target.closest("[data-ma-done]") : null;
    if (!done || !multiAdd) return;
    closeBottomSheets([multiAdd.ctx === "plus" ? plusCtrl : diaryAddCtrl]);
  });

  document.addEventListener("htmx:afterSwap", function (evt) {
    var t = evt.detail && evt.detail.target;
    if (!t || !multiAdd) return;
    if ((t.classList && t.classList.contains("picker-results")) || t.id === "plus-quick-list") renderMultiAdd();
  });

  // ---------- 任务 058：训练草稿——保存成功后清掉；运动页提示「有一次没保存的训练 · 继续」 ----------
  function syncWorkoutDraftUI() {
    var onWorkoutForm = Boolean(document.getElementById("workout-form"));
    try {
      var saving = window.sessionStorage.getItem("fitlog_wk_saving");
      if (saving && !onWorkoutForm) {
        window.localStorage.removeItem(saving);
        window.sessionStorage.removeItem("fitlog_wk_saving");
      }
    } catch (e) { /* 忽略 */ }
    var rows = document.querySelectorAll("[data-wk-draft-row]");
    if (!rows.length) return;
    var best = null;
    try {
      for (var i = 0; i < window.localStorage.length; i++) {
        var k = window.localStorage.key(i) || "";
        if (k.indexOf("fitlog_workout_draft:new:") !== 0) continue;
        var d = JSON.parse(window.localStorage.getItem(k) || "null");
        if (!d || Date.now() - (d.savedAt || 0) > 24 * 3600 * 1000) continue;
        if (!best || d.savedAt > best.savedAt) best = { key: k, savedAt: d.savedAt };
      }
    } catch (e) { best = null; }
    rows.forEach(function (row) {
      row.hidden = !best;
      if (!best) return;
      var date = best.key.slice("fitlog_workout_draft:new:".length);
      var link = row.hasAttribute("data-wk-draft-link") ? row : row.querySelector("[data-wk-draft-link]");
      if (link) link.setAttribute("href", "/exercise/workout/new" + (date ? "?date=" + encodeURIComponent(date) : ""));
    });
  }
  syncWorkoutDraftUI();
  document.addEventListener("htmx:afterSettle", syncWorkoutDraftUI);
})();

// 基础代谢切换兼容原生选择框和移动端选择面板。隐藏数值不参与校验和提交。
document.addEventListener("change", function (event) {
  const select = event.target;
  if (!select.matches('#settings-profile select[name="bmr_formula"]')) return;
  const manual = select.form.querySelector("[data-manual-bmr]");
  manual.hidden = select.value !== "manual";
  manual.querySelector("input").disabled = manual.hidden;
  select.form.querySelector("[data-auto-bmr]").hidden = select.value !== "auto";
});
