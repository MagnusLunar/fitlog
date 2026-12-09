/* 检查更新（任务 062）
 *
 * - 每次打开 APP / 网页（每个会话一次）在后台问 /settings/update；服务端 24 小时内只联网一次，
 *   有新版就点亮「更多」「设置」上的小红点，不弹窗、不自动下载。
 * - 设置 → 通用 → 关于 →「检查更新」：总是联网查；有新版打开更新面板。
 * - APP 里（有 FitlogApp.startUpdate）面板按钮是「下载并安装」：安卓壳先备份数据，再下载、核对哈希、
 *   调起系统安装界面，进度通过 fitlog:update-state 事件传回来。电脑 / 浏览器里只给下载页链接。
 */
(function () {
  "use strict";

  var AUTO_KEY = "fitlog-upd-auto";
  var info = null;       // 最近一次检查结果
  var checking = false;
  var nativeStage = "idle";

  function bridge() {
    var app = window.FitlogApp;
    return app && typeof app.startUpdate === "function" ? app : null;
  }

  function q(sel) { return document.querySelector(sel); }

  function fmtSize(bytes) {
    return bytes > 0 ? (bytes / 1048576).toFixed(1) + " MB" : "";
  }

  function setDots(on) {
    document.querySelectorAll("[data-upd-dot]").forEach(function (el) { el.hidden = !on; });
  }

  function setMeta(text, kind) {
    var meta = q("[data-upd-meta]");
    if (!meta) return;
    meta.textContent = "";
    meta.classList.toggle("is-overdue", kind === "new");
    meta.classList.toggle("is-err", kind === "err");
    if (kind === "new") {
      var dot = document.createElement("span");
      dot.className = "sd-dot";
      dot.setAttribute("aria-hidden", "true");
      meta.appendChild(dot);
    }
    meta.appendChild(document.createTextNode(text || ""));
  }

  function fetchStatus(force) {
    return fetch("/settings/update" + (force ? "?force=1" : ""), {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    }).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }

  // ---------- 面板 ----------

  function fillSheet(res) {
    var latest = res.latest || {};
    var apk = latest.apk || null;
    var app = bridge();
    var ver = q("[data-upd-ver]");
    var sub = q("[data-upd-sub]");
    var notes = q("[data-upd-notes]");
    var hint = q("[data-upd-hint]");
    var go = q("[data-upd-go]");
    var page = q("[data-upd-page]");
    if (!ver) return;
    ver.textContent = latest.version || "";
    var parts = ["当前 " + (res.current || "")];
    if (app && apk && apk.size) parts.push(fmtSize(apk.size));
    sub.textContent = parts.join(" · ");
    notes.textContent = latest.notes || "这个版本没有写更新说明。";
    if (latest.release_url) page.href = latest.release_url;
    if (app && apk) {
      go.hidden = false;
      page.hidden = true;
      hint.textContent = "更新前会先把数据备份到「下载/热量账本」。安装时系统会请你确认；第一次还要允许本应用安装应用。";
    } else {
      go.hidden = true;
      page.hidden = false;
      hint.textContent = app
        ? "这个版本没有能直接安装的安装包，请到下载页查看。"
        : "电脑版：在服务器上拉取新代码后重新构建 Docker（见 README）。手机版可以在 APP 里直接更新。";
    }
    resetProgress();
    if (app && typeof app.updateStatus === "function") {
      try {
        var st = JSON.parse(app.updateStatus() || "{}");
        if (st && st.stage && st.stage !== "idle" && st.version === latest.version) applyState(st);
      } catch (e) { /* 忽略 */ }
    }
  }

  function resetProgress() {
    nativeStage = "idle";
    var prog = q("[data-upd-progress]");
    if (prog) prog.hidden = true;
    var go = q("[data-upd-go]");
    if (go) { go.disabled = false; go.textContent = "下载并安装"; }
  }

  function applyState(st) {
    var prog = q("[data-upd-progress]");
    var bar = q("[data-upd-bar]");
    var stageEl = q("[data-upd-stage]");
    var go = q("[data-upd-go]");
    if (!prog || !st) return;
    nativeStage = st.stage || "idle";
    var busy = nativeStage === "backup" || nativeStage === "download" || nativeStage === "verify" || nativeStage === "install";
    prog.hidden = nativeStage === "idle";
    prog.classList.toggle("is-err", nativeStage === "error");
    prog.classList.toggle("is-indet", nativeStage === "backup");
    var pct = typeof st.pct === "number" ? st.pct : (nativeStage === "backup" ? 0 : 100);
    if (bar) bar.style.width = (nativeStage === "error" ? 0 : pct) + "%";
    var msg = st.message || "";
    if (nativeStage === "download" && typeof st.pct === "number") msg = "正在下载… " + st.pct + "%";
    if (nativeStage === "install" && !msg) msg = "正在打开系统安装…";
    if (stageEl) stageEl.textContent = msg;
    if (go) {
      go.disabled = busy;
      go.textContent = busy ? "正在更新…" : (nativeStage === "ready" ? "安装" : (nativeStage === "error" ? "重试" : "下载并安装"));
    }
  }

  function startInstall() {
    var app = bridge();
    if (!app || !info || !info.latest || !info.latest.apk) return;
    if (nativeStage === "ready" && typeof app.installUpdate === "function") {
      app.installUpdate();
      return;
    }
    var apk = info.latest.apk;
    var res = String(app.startUpdate(JSON.stringify({
      version: info.latest.version,
      url: apk.url,
      sha256: apk.sha256,
      size: apk.size || 0,
    })) || "");
    if (res.indexOf("invalid:") === 0) {
      applyState({ stage: "error", message: res.slice(8) });
    }
  }

  function manualCheck() {
    if (checking) return;
    checking = true;
    setMeta("检查中…", "");
    fetchStatus(true).then(function (res) {
      info = res;
      setDots(Boolean(res.available));
      if (res.available) {
        setMeta("有新版本 " + res.latest.version, "new");
        fillSheet(res);
        if (window.fitlogUpdateSheet) window.fitlogUpdateSheet.open();
      } else if (res.error) {
        setMeta(res.error, "err");
      } else {
        setMeta("已是最新版本", "");
      }
    }).catch(function () {
      setMeta("检查失败，请稍后再试", "err");
    }).then(function () {
      checking = false;
    });
  }

  function autoCheck() {
    if (!document.body || !document.body.classList.contains("has-nav")) return;
    try {
      if (window.sessionStorage.getItem(AUTO_KEY)) return;
      window.sessionStorage.setItem(AUTO_KEY, "1");
    } catch (e) { /* 无痕模式等：照常检查 */ }
    fetchStatus(false).then(function (res) {
      info = res;
      setDots(Boolean(res.available));
      if (res.available) setMeta("有新版本 " + res.latest.version, "new");
    }).catch(function () { /* 自动检查失败不打扰 */ });
  }

  document.addEventListener("click", function (evt) {
    var t = evt.target;
    if (!t || !t.closest) return;
    if (t.closest("[data-upd-check]")) {
      evt.preventDefault();
      manualCheck();
      return;
    }
    if (t.closest("[data-upd-go]")) {
      evt.preventDefault();
      startInstall();
    }
  });

  window.addEventListener("fitlog:update-state", function (evt) {
    var st = evt.detail || {};
    if (info && info.latest && st.version && st.version !== info.latest.version) return;
    applyState(st);
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", autoCheck);
  } else {
    autoCheck();
  }
})();
