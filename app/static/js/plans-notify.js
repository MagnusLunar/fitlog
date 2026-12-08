// 计划通知：全站登录后页面加载。
// 浏览器：每 30 秒轮询 /plans/due，通过 Service Worker 弹通知。
// 安卓 APP（window.FitlogApp 存在）：到点提醒由原生 AlarmManager 负责，这里不轮询，
// 只负责通知状态胶囊、首次申请权限、计划变更后通知原生重排闹钟、设置 → 通用里的通知权限行 / 面板 / 上次启动。
(function () {
  "use strict";

  var POLL_MS = 30000;
  var SW_WAIT_MS = 3000;
  var pollTimer = null;
  var swReadyPromise = null;

  function isInApp() {
    return typeof window.FitlogApp !== "undefined" && window.FitlogApp !== null;
  }

  // ---------- 安卓 APP：JS 桥 FitlogApp（见 MainActivity.FitlogJsBridge） ----------
  var AUTO_ASKED_KEY = "fitlog.notifyAutoAsked";
  var ASK_AFTER_SAVE_KEY = "fitlog.askNotifyAfterSave";

  function appHas(name) {
    return isInApp() && typeof window.FitlogApp[name] === "function";
  }

  function appCall(name) {
    if (!appHas(name)) return "";
    try {
      var r = window.FitlogApp[name]();
      return r === undefined || r === null ? "" : String(r);
    } catch (e) {
      return "";
    }
  }

  function appNotifyState() {
    return appCall("notifyState");
  }

  function syncReminders() {
    appCall("syncReminders");
  }

  // 第一次需要时才申请：打开某个计划的提醒开关、或新建 / 保存了一个开着提醒的计划之后，
  // 状态还是「没问过」就自动弹一次系统权限框；自动弹窗只有这一次（之后靠计划页的「开启通知」按钮）。
  function maybeAutoRequestNotify() {
    if (!appHas("requestNotify")) return;
    if (appNotifyState() !== "default") return;
    try {
      if (window.localStorage.getItem(AUTO_ASKED_KEY)) return;
      window.localStorage.setItem(AUTO_ASKED_KEY, "1");
    } catch (e) { /* 存储不可用时照样问这一次 */ }
    try { window.FitlogApp.requestNotify(); } catch (e) { /* 忽略 */ }
  }

  function canNotify() {
    if (isInApp()) return false;
    return typeof window.Notification !== "undefined" && window.isSecureContext !== false;
  }

  function waitForActive(reg) {
    if (!reg) return Promise.resolve(null);
    if (reg.active) return Promise.resolve(reg);
    var worker = reg.installing || reg.waiting;
    if (!worker) {
      // 兜底：若 SW 作用域覆盖当前页，navigator.serviceWorker.ready 会返回已激活的 registration
      return Promise.race([
        navigator.serviceWorker.ready.catch(function () { return null; }),
        new Promise(function (resolve) { window.setTimeout(function () { resolve(reg.active ? reg : null); }, SW_WAIT_MS); }),
      ]);
    }
    return new Promise(function (resolve) {
      var done = false;
      function finish(val) {
        if (done) return;
        done = true;
        resolve(val);
      }
      var timer = window.setTimeout(function () { finish(reg.active ? reg : null); }, SW_WAIT_MS);
      worker.addEventListener("statechange", function () {
        if (worker.state === "activated" || reg.active) {
          window.clearTimeout(timer);
          finish(reg);
        } else if (worker.state === "redundant") {
          window.clearTimeout(timer);
          finish(null);
        }
      });
    });
  }

  function getSWRegistration() {
    if (!("serviceWorker" in navigator) || !canNotify()) {
      return Promise.resolve(null);
    }
    if (!swReadyPromise) {
      swReadyPromise = navigator.serviceWorker
        .register("/static/js/plans-sw.js")
        .then(waitForActive)
        .catch(function () {
          return null;
        });
    }
    return swReadyPromise;
  }

  function fallbackNotification(title, body, tag) {
    try {
      new Notification(title, { body: body, tag: tag });
    } catch (e) { /* 忽略 */ }
  }

  function showOneNotification(item) {
    if (!canNotify() || Notification.permission !== "granted") return;
    var title = item.title || "计划提醒";
    var opts = {
      body: item.body || "",
      tag: item.tag || undefined,
      icon: "/static/favicon.svg",
      data: { action_url: item.action_url || "" },
    };
    getSWRegistration().then(function (reg) {
      if (reg && typeof reg.showNotification === "function") {
        if (item.action_label && item.action_url) {
          opts.actions = [{ action: "do", title: item.action_label }];
        }
        reg.showNotification(title, opts).catch(function () {
          fallbackNotification(title, opts.body, opts.tag);
        });
        return;
      }
      fallbackNotification(title, opts.body, opts.tag);
    });
  }

  function refreshTodayCard() {
    var el = document.getElementById("plans-today");
    if (el && window.htmx) {
      window.htmx.ajax("GET", "/plans/today", { target: "#plans-today", swap: "outerHTML" });
    }
  }

  function pollDue() {
    if (!canNotify() || Notification.permission !== "granted") return;
    fetch("/plans/due", {
      method: "POST",
      credentials: "same-origin",
    })
      .then(function (resp) {
        if (!resp.ok) return [];
        return resp.json();
      })
      .then(function (items) {
        if (!Array.isArray(items) || items.length === 0) return;
        items.forEach(showOneNotification);
        refreshTodayCard();
      })
      .catch(function () {
        // 离线或临时中断，等下次轮询
      });
  }

  function startPolling() {
    if (!canNotify() || Notification.permission !== "granted") return;
    if (pollTimer) return;
    getSWRegistration();
    pollDue();
    pollTimer = window.setInterval(pollDue, POLL_MS);
  }

  // 状态胶囊：电脑端用全称，手机顶栏放不下，用简称（CSS 切换 .nc-l / .nc-s）
  function setChipText(chip, full, short) {
    chip.textContent = "";
    var l = document.createElement("span");
    l.className = "nc-l";
    l.textContent = full;
    chip.appendChild(l);
    if (short) {
      var s = document.createElement("span");
      s.className = "nc-s";
      s.textContent = short;
      chip.appendChild(s);
    }
  }

  function makeActionChip(cls, full, short, onClick) {
    var chip = document.createElement("span");
    chip.className = "notif-chip is-action " + cls;
    chip.setAttribute("role", "button");
    chip.tabIndex = 0;
    setChipText(chip, full, short);
    chip.addEventListener("click", onClick);
    chip.addEventListener("keydown", function (evt) {
      if (evt.key === "Enter" || evt.key === " ") {
        evt.preventDefault();
        onClick();
      }
    });
    return chip;
  }

  // APP 版状态胶囊：granted 已开启；default / denied 「开启通知」按钮；blocked 点了去系统设置
  function renderAppStatus(box) {
    if (!appHas("notifyState")) return;
    var state = appNotifyState();
    if (state === "granted") {
      var ok = document.createElement("span");
      ok.className = "notif-chip notif-on";
      setChipText(ok, "通知已开启", "通知已开启");
      box.appendChild(ok);
      return;
    }
    if (state === "blocked") {
      box.appendChild(makeActionChip("notif-denied", "通知被关闭", "通知被关闭", function () {
        if (appHas("openNotifySettings")) window.FitlogApp.openNotifySettings();
      }));
      return;
    }
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "secondary outline notif-enable-btn";
    btn.textContent = "开启通知";
    btn.addEventListener("click", function () {
      if (appHas("requestNotify")) window.FitlogApp.requestNotify();
    });
    box.appendChild(btn);
  }

  function renderNotifStatus() {
    var box = document.querySelector("[data-notif-status]");
    if (!box) return;
    box.innerHTML = "";

    if (isInApp()) {
      renderAppStatus(box);
      return;
    }

    if (!canNotify()) {
      var unsup = document.createElement("span");
      unsup.className = "notif-chip notif-muted";
      setChipText(unsup, "请用 localhost 打开才能收到通知", "无法通知");
      box.appendChild(unsup);
      return;
    }

    var perm = Notification.permission;
    if (perm === "granted") {
      var ok = document.createElement("span");
      ok.className = "notif-chip notif-on";
      setChipText(ok, "浏览器通知已开启", "通知已开启");
      box.appendChild(ok);
      return;
    }

    if (perm === "denied") {
      var wrap = document.createElement("div");
      wrap.className = "notif-denied-wrap";
      var chip = document.createElement("span");
      chip.className = "notif-chip notif-denied";
      setChipText(chip, "通知被浏览器拦截", "通知被拦截");
      var tip = document.createElement("small");
      tip.className = "muted notif-denied-tip";
      tip.textContent = "请到浏览器地址栏的网站设置里允许通知";
      wrap.appendChild(chip);
      wrap.appendChild(tip);
      box.appendChild(wrap);
      return;
    }

    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "secondary outline notif-enable-btn";
    btn.textContent = "开启通知";
    btn.addEventListener("click", function () {
      Notification.requestPermission().then(function () {
        renderNotifStatus();
        startPolling();
      });
    });
    box.appendChild(btn);
  }

  // ---------- 安卓 APP：事件与同步 ----------
  function refreshHomePlans() {
    if (!document.getElementById("home-plans-mobile") && !document.getElementById("home-plans-desktop")) return;
    fetch(window.location.href, { credentials: "same-origin" })
      .then(function (resp) { return resp.ok ? resp.text() : ""; })
      .then(function (html) {
        if (!html) return;
        var doc = new DOMParser().parseFromString(html, "text/html");
        ["home-plans-mobile", "home-plans-desktop", "home-water-mobile", "water-card"].forEach(function (id) {
          var nextEl = doc.getElementById(id);
          var curEl = document.getElementById(id);
          if (nextEl && curEl) curEl.outerHTML = nextEl.outerHTML;
        });
      })
      .catch(function () { /* 下次进入页面时会刷新 */ });
  }

  // ---------- 设置 → 通用（任务 054）：通知权限行、底部面板、上次启动 ----------
  var NOTIFY_PILL = {
    granted: { text: "已开启", cls: "is-on" },
    "default": { text: "未开启", cls: "is-off" },
    denied: { text: "未开启", cls: "is-off" },
    blocked: { text: "被关闭", cls: "is-warn" },
  };

  // 按 deviceBrand() 在面板的品牌列表里找本机；找不到用「原生安卓及其他」（key = other）
  function pickBrandItem() {
    var items = document.querySelectorAll("[data-gen-brand]");
    var brand = appCall("deviceBrand").toLowerCase();
    var fallback = null;
    var hit = null;
    Array.prototype.forEach.call(items, function (li) {
      if (li.getAttribute("data-gen-brand") === "other") fallback = li;
      if (hit || !brand) return;
      var keys = (li.getAttribute("data-match") || "").split(",").filter(Boolean);
      for (var i = 0; i < keys.length; i++) {
        if (brand.indexOf(keys[i]) >= 0) { hit = li; return; }
      }
    });
    return { item: hit || fallback, matched: Boolean(hit) };
  }

  function makeGenButton(label, act) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "gen-step-btn is-inline";
    btn.setAttribute("data-gen-act", act);
    btn.textContent = label;
    return btn;
  }

  function renderGeneral() {
    var group = document.querySelector('[data-gen-group="notify"]');
    var row = document.querySelector("[data-gen-startup]");
    if (!isInApp()) return;

    // 关于 → 诊断信息（任务 055）：老版本 APK 没有这个接口时不显示
    var diagRow = document.querySelector("[data-gen-diag]");
    if (diagRow) diagRow.hidden = !appHas("copyDiagnostics");

    if (group) {
      // 老版本 APK 没有这个接口：整组隐藏，免得点了没反应
      group.hidden = !appHas("notifyState");
      var state = appNotifyState() || "default";
      var info = NOTIFY_PILL[state] || NOTIFY_PILL["default"];
      var pill = group.querySelector("[data-gen-notify-pill]");
      if (pill) {
        pill.hidden = false;
        pill.textContent = info.text;
        pill.className = "gen-pill " + info.cls;
      }

      // 面板第 1 步：已开启显示「✓ 已开启」；default / denied「去开启」；blocked「去设置」
      var act = document.querySelector("[data-gen-notify-act]");
      if (act) {
        act.textContent = "";
        if (state === "granted") {
          var ok = document.createElement("span");
          ok.className = "gen-step-ok";
          ok.textContent = "✓ 已开启";
          act.appendChild(ok);
        } else if (state === "blocked") {
          act.appendChild(makeGenButton("去设置", "open-notify-settings"));
        } else {
          act.appendChild(makeGenButton("去开启", "request-notify"));
        }
      }

      // 面板第 2、3 步：本机品牌的菜单路径；「不需要」的那一步整步隐藏，后面的序号顺延
      var picked = pickBrandItem();
      var item = picked.item;
      Array.prototype.forEach.call(document.querySelectorAll("[data-gen-brand]"), function (li) {
        var tag = li.querySelector(".gen-local");
        if (tag) tag.hidden = !(picked.matched && li === item);
      });
      var no = 1;
      ["autostart", "background"].forEach(function (key) {
        var step = document.querySelector('[data-gen-step="' + key + '"]');
        var sep = document.querySelector('[data-gen-step-sep="' + key + '"]');
        if (!step) return;
        var path = item ? item.getAttribute("data-" + key) || "" : "";
        var need = Boolean(path);
        step.hidden = !need;
        if (sep) sep.hidden = !need;
        if (!need) return;
        no += 1;
        var noEl = step.querySelector("[data-gen-step-no]");
        if (noEl) noEl.textContent = String(no);
        var pathEl = step.querySelector("[data-gen-step-path]");
        if (pathEl) pathEl.textContent = path;
      });
    }

    // 关于 → 上次启动：只在 APP 里、有记录时显示
    if (row) {
      var text = appCall("startupTiming");
      var textEl = row.querySelector("[data-gen-startup-text]");
      if (textEl) {
        // 每一段（总 / Python / 服务 / 就绪 / 首屏）不拆开，换行只发生在段与段之间
        textEl.textContent = "";
        var parts = text ? text.split(" · ") : [];
        parts.forEach(function (part, i) {
          var span = document.createElement("span");
          span.textContent = part + (i < parts.length - 1 ? " ·" : "");
          if (i > 0) textEl.appendChild(document.createTextNode(" "));
          textEl.appendChild(span);
        });
      }
      row.hidden = !text;
    }
  }

  document.addEventListener("click", function (evt) {
    var diagBtn = evt.target && evt.target.closest ? evt.target.closest("[data-gen-diag]") : null;
    if (diagBtn) {
      var copied = false;
      try { copied = appHas("copyDiagnostics") && window.FitlogApp.copyDiagnostics() === "ok"; } catch (e) { copied = false; }
      if (window.FitlogToast) {
        if (copied) window.FitlogToast.show("已复制，可以粘贴给开发者", { tone: "info" });
        else window.FitlogToast.show("复制失败，请稍后重试。");
      }
      return;
    }
    var target = evt.target && evt.target.closest ? evt.target.closest("[data-gen-act]") : null;
    if (target) {
      var act = target.getAttribute("data-gen-act");
      if (act === "request-notify" && appHas("requestNotify")) window.FitlogApp.requestNotify();
      else if (act === "open-notify-settings" && appHas("openNotifySettings")) window.FitlogApp.openNotifySettings();
      else if (act === "open-app" && appHas("openAppSettings")) window.FitlogApp.openAppSettings();
      return;
    }
    // 打开面板时再刷新一次，保证状态是最新的
    var openBtn = evt.target && evt.target.closest ? evt.target.closest('[data-sd-open="notify"]') : null;
    if (openBtn) renderGeneral();
  });

  if (isInApp()) {
    // 原生回传权限状态（弹框结果、从系统设置回来）
    window.addEventListener("fitlog:notify-state", function () {
      renderNotifStatus();
      renderGeneral();
    });
    // 通知按钮在后台记录完成：刷新计划卡和首页计划条
    window.addEventListener("fitlog:reminders-changed", function () {
      refreshTodayCard();
      refreshHomePlans();
    });

    // 计划新建 / 编辑 / 删除 / 提醒开关成功后通知原生重排闹钟（打卡、饮水不需要：到点时原生实时计算）。
    // 提醒开关走 htmx；新建 / 编辑 / 删除 / 快速添加是整页表单提交后跳回 /plans，
    // 所以进入 /plans 页面时也同步一次。
    var PLAN_WRITE_RE = /^\/plans(\/\d+(\/delete|\/remind)?|\/quick\/[^/]+)?$/;
    document.addEventListener("htmx:afterRequest", function (evt) {
      var d = evt.detail || {};
      if (!d.successful) return;
      var cfg = d.requestConfig || {};
      if (String(cfg.verb || "").toLowerCase() !== "post") return;
      var path = String(cfg.path || "").split("?")[0];
      if (!PLAN_WRITE_RE.test(path)) return;
      syncReminders();
      var remindMatch = path.match(/^\/plans\/(\d+)\/remind$/);
      if (remindMatch) {
        // 按计划 id 找到这一行的开关（detail.elt 是换内容的目标，不是这个开关所在的表单）
        var cb = document.querySelector('form[hx-post="/plans/' + remindMatch[1] + '/remind"] input[name="remind"]');
        if (cb && cb.checked) maybeAutoRequestNotify();
      }
    });

    // 计划表单保存且提醒开着：记一下，跳回 /plans 后再申请权限（「之后」）
    document.addEventListener("submit", function (evt) {
      var form = evt.target;
      if (!form || form.id !== "plan-form") return;
      var cb = form.querySelector('input[name="remind"]');
      try {
        if (cb && cb.checked) window.sessionStorage.setItem(ASK_AFTER_SAVE_KEY, "1");
        else window.sessionStorage.removeItem(ASK_AFTER_SAVE_KEY);
      } catch (e) { /* 忽略 */ }
    }, true);
    // 保存失败时表单被换回来（页面没有跳转），这次不算
    document.addEventListener("fitlog:main-swapped", function () {
      try { window.sessionStorage.removeItem(ASK_AFTER_SAVE_KEY); } catch (e) { /* 忽略 */ }
    });

    if (window.location.pathname === "/plans") {
      var asked = false;
      try {
        asked = window.sessionStorage.getItem(ASK_AFTER_SAVE_KEY) === "1";
        window.sessionStorage.removeItem(ASK_AFTER_SAVE_KEY);
      } catch (e) { /* 忽略 */ }
      syncReminders();
      if (asked) maybeAutoRequestNotify();
    }
    renderGeneral();
    document.addEventListener("fitlog:main-swapped", renderGeneral);
  }

  document.addEventListener("visibilitychange", function () {
    if (isInApp()) {
      if (!document.hidden) {
        refreshTodayCard();
        renderNotifStatus();
        renderGeneral();
      }
      return;
    }
    if (!document.hidden) {
      refreshTodayCard();
      if (canNotify() && Notification.permission === "granted") {
        pollDue();
      }
    }
  });

  renderNotifStatus();
  if (canNotify() && Notification.permission === "granted") {
    startPolling();
  }
})();
