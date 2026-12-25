// 由 check_mobile_layout.py 提供离线页面。仅测试调用，不打包到 APP。
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const assert = require("node:assert/strict");

const widths = [320, 360, 369, 375, 390, 412];
const scales = [100, 115, 130, 144, 150];
const origin = "http://127.0.0.1:8091";
const { pages, samples, screenshots } = JSON.parse(fs.readFileSync(0, "utf8"));

function playwright() {
  for (const name of ["playwright", "playwright-core"]) {
    try { return require(name); } catch (err) { if (err.code !== "MODULE_NOT_FOUND") throw err; }
  }
  // Windows 的 Playwright 也可能由工具自带，使用浏览器缓存登记的驱动。
  if (process.env.LOCALAPPDATA) {
    const links = path.join(process.env.LOCALAPPDATA, "ms-playwright", ".links");
    for (const link of fs.existsSync(links) ? fs.readdirSync(links) : []) {
      const dir = fs.readFileSync(path.join(links, link), "utf8").trim();
      if (path.isAbsolute(dir) && fs.existsSync(path.join(dir, "package.json")) &&
          require(path.join(dir, "package.json")).name === "playwright-core") return require(dir);
    }
  }
  return null;
}

async function offline(route) {
  const url = new URL(route.request().url());
  if (url.origin !== origin) return route.abort();
  const key = url.pathname + url.search;
  if (url.pathname === "/settings/update") {
    return route.fulfill({ json: { available: true, latest: { version: "1.2.3", notes: "示例更新" } } });
  }
  if (Object.hasOwn(samples, key)) return route.fulfill({ contentType: "text/html; charset=utf-8", body: samples[key] });
  if (/^\/static\/[\w/.-]+\.(css|js|woff2|svg)$/.test(url.pathname)) {
    return route.fulfill({ path: path.join("app", url.pathname) });
  }
  return route.abort();
}

// 同一个模板在不同入口、标签页和浮层里的可用宽度不同。通过界面自身的事件打开，
// 再等待实际内容出现，防止因按钮或异步请求失效而只检查到背景页。
function scenarios(pages) {
  const cases = pages.map(url => ({ url, name: url.slice(1) || "home", ready: "main.container" }));
  function add(name, url, ready, ...actions) { cases.push({ name, url, ready, actions }); }

  const guide = "/welcome/setup";
  const next = "#guide-next";
  const profile = () => {
    const f = document.querySelector("#guide").elements;
    f.sex.value = "female";
    f.birth_year.value = f.birth_year.max - 25;
    f.height_cm.value = "170";
  };
  const weight = () => { document.querySelector("[name=current_weight_kg]").value = "68.5"; };
  add("guide-weight", guide, "[name=current_weight_kg]", profile, next);
  add("guide-metabolism", guide, "[data-guide-link]", profile, next, () => {
    const input = document.querySelector("[name=body_fat_pct]");
    input.value = "30.5";
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  add("guide-activity", guide, "[name=activity]", profile, next, weight, next);
  add("guide-goals", guide, "[name=kcal]", profile, next, weight, next, "[value=light]", next);

  const plus = "[data-plus-toggle]";
  const recent = "#plus-sheet [data-recent-add]";
  add("plus", "/", recent, plus);
  add("plus-water", "/", "[data-plus-water-edit]", plus, function holdWater() {
    document.querySelector("#plus-sheet [data-plus-water]").dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true, pointerType: "touch" }));
  });
  add("plus-qty", "/", "#plus-qty-sheet [data-pqty-root]", plus, recent);
  add("confirm", "/", "#app-confirm-dialog[open] input", () => {
    window.appConfirm({ title: "修改饮水量", message: "请输入这次的饮水量", input: { value: "1250", suffix: "ml" } });
  });

  const diary = "[data-open-diary-add=lunch]";
  const quick = "[data-quick-tab=quick]";
  const select = "#sheet-select-dialog[open] .ssel-opt";
  add("diary-water", "/diary", "#diary-water.is-expanded .water-total", "[data-water-expand]");
  add("diary-edit", "/diary", ".md-it-ops", "[data-md-entry-toggle]");
  add("diary-calendar", "/diary", ".date-pop-day", ".md-date-pick");
  add("diary-add", "/diary", "#quick-text", diary, quick);
  add("diary-meal", "/diary", select, diary, "[data-sheet-meal-pick]");
  add("diary-scan", "/diary", "#label-tip-dialog[open]", diary, quick, "[data-label-scan]");
  add("diary-one", "/diary", "#diary-add .picker-results .pick", diary, "[data-quick-tab=one]",
      () => document.querySelector("#diary-add .picker-search").focus());
  add("diary-review", "/diary", "#quick-confirm .quick-item", diary, quick, () => {
    document.querySelector("#quick-text").value = "待确认的示例食品 100g";
    document.querySelector("[data-quick-panel=quick]").requestSubmit();
  });

  const workout = "/exercise/workout/new?day=1";
  const open = "[data-open-quick-modal]";
  add("movement-intensity", "/movements/new", select, "select[name=intensity]");
  add("exercise-quick", "/exercise", "#quick-add-dialog[open] [data-quick-panel=single]", open);
  add("exercise-day", "/exercise", "#quick-add-dialog[open] [data-quick-panel=day]", open, "[data-quick-tab=day]");
  add("exercise-types", "/exercise", select, open, "[data-exq-all]");
  add("exercise-edit", "/exercise", ".manual-edit[open] .manual-panel", ".manual-edit summary");
  add("exercise-duration", "/exercise", ".duration-edit:not(.manual-edit)[open] .duration-panel",
      ".duration-edit:not(.manual-edit) summary");
  add("workout-menu", workout, ".mx-more-menu[open] .mx-more-pop", ".mx-more-btn");
  add("workout-pick", workout, "#pick-results .pick", () => document.querySelector("#movement-search").focus());
  add("weight-edit", "/weight", "[data-weight-edit-input]", "[data-weight-edit-open]");
  add("plans-check", "/plans", "#plans-day-pop [data-plan-day-card]", ".today[data-plan-day-trigger]");
  add("plans-water", "/plans/new", "#water-time-list input", "[data-plan-kind][value=water]", "[data-gen-water-times]");

  for (const key of ["profile", "goals", "exercise", "llm", "data", "password"]) {
    const hash = "#settings-" + key;
    add("settings-" + key, (key === "password" ? "/settings?web=1" : "/settings") + hash, hash);
  }
  add("settings-bmr", "/settings#settings-profile", "[name=manual_bmr]", () => {
    const select = document.querySelector("[name=bmr_formula]");
    select.value = "manual";
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  const settings = "/settings#settings-data";
  for (const key of ["export", "backup", "notify", "privacy"]) {
    add("sheet-" + key, settings, "#sd-" + key + "-sheet", "[data-sd-open=" + key + "]");
  }
  add("sheet-update", settings, "#sd-update-sheet [data-upd-ver]", "[data-upd-check]");
  add("sheet-activity", "/settings#settings-profile", select, "select[name=activity]");
  add("sheet-day-start", settings, select, "select[data-day-start]");
  return cases;
}

async function openScenario(page, scenario) {
  // 只切换 hash 不会重载文档，先离开上一张设置页，避免把已打开的面板带入下一组。
  if (scenario.url.includes("#")) await page.goto("about:blank");
  await page.goto(origin + scenario.url);
  await page.addStyleTag({ content: "*, *::before, *::after { transition: none !important; animation: none !important; }" });
  await page.evaluate(() => {
    document.querySelectorAll("details:not(.act-pop)").forEach(el => { el.open = true; });
    document.querySelectorAll("[data-expand-btn][aria-expanded=false]").forEach(el => el.click());
  });
  for (const action of scenario.actions || []) {
    if (typeof action === "function") await page.evaluate(action);
    else {
      const el = page.locator(action).first();
      await el.waitFor({ state: "attached" });
      await el.evaluate(node => node.click());
    }
  }
  const ready = page.locator(scenario.ready).first();
  await ready.waitFor();
  if (scenario.actions) await ready.evaluate(el => {
    const rect = el.getBoundingClientRect();
    if (rect.top > innerHeight || rect.bottom < 0) el.scrollIntoView({ block: "center", behavior: "instant" });
  });
  if (scenario.url.startsWith("/recipes/")) await page.locator(".preview-table").waitFor();
}

// 在网页内检查。页面本身限制横移后，仍需发现被边界裁掉的文字、数字和按钮。
async function inspect(scale) {
  const root = document.documentElement;
  const baseSize = parseFloat(getComputedStyle(document.body).fontSize) /
    (parseFloat(root.style.webkitTextSizeAdjust) || 100);
  root.style.webkitTextSizeAdjust = scale + "%";
  await document.fonts.ready;
  await new Promise(requestAnimationFrame);
  const size = parseFloat(getComputedStyle(document.body).fontSize);
  if (Math.abs(size - baseSize * scale) > 0.1) throw Error("模拟字号未生效，请检查浏览器");

  const width = root.clientWidth;
  const problems = new Set();
  let first;
  function report(el, message) {
    first ||= el;
    problems.add(message);
  }
  if (root.scrollWidth > width + 1 || innerWidth > width + 1 || visualViewport.pageLeft > 1) {
    problems.add("整页超宽或横移");
  }

  const cells = [
    ".hm-row", ".hm-mini", ".hm-m", ".hm-hero", ".md-sum-m", ".mx-w-left", ".mx-stats4 > div",
    ".mx-mix-it", ".w-hero .b-mini", ".plans-item-mid", ".adherence-row .stat", ".r-d-top > *", ".bal-d-top > *",
  ].join(",");
  const horizontal = [
    ".hm-plans-row", ".folder-tabs", ".mx-tdays", ".ex-actions", ".template-picker .chip-row", ".r-macro-share",
    ".status-mix", ".table-wrap", ".recipe-preview", ".range-row", ".ai-toc", ".ai-box .markdown", "pre",
  ].join(",");
  // 不同浮层本来就会互相遮挡。只在同一层内比较相邻文字。
  const layers = [
    "dialog", "[role=dialog]", ".act-pop[open]", ".date-pop", ".tabbar", ".save-bar", ".welcome-scroll",
    ".picker-results", ".pick-results", ".toast", ".exq-scroll",
  ].join(",");
  const cache = new Map();
  function limits(el) {
    if (!el || el === document.body) return { left: 0, right: width };
    if (cache.has(el)) return cache.get(el);
    const style = getComputedStyle(el);
    const parent = limits(el.parentElement);
    let box = parent;
    if (style.clip !== "auto" || style.clipPath !== "none" || style.textOverflow === "ellipsis") {
      box = null;
    } else if (parent && (el.matches(cells) || (style.overflowX !== "visible" && style.display !== "inline"))) {
      const rect = el.getBoundingClientRect();
      if (["auto", "scroll"].includes(style.overflowX) && el.scrollWidth > el.clientWidth + 1) {
        if (!el.matches(horizontal) || rect.left < -1 || rect.right > width + 1) {
          report(el, (el.id || el.className) + " 出现意外的内部横滑");
        }
        box = null;
      } else {
        box = { left: Math.max(parent.left, rect.left), right: Math.min(parent.right, rect.right) };
      }
    }
    cache.set(el, box);
    return box;
  }
  const lines = [];
  function measure(el, rect, label, clip, compare) {
    if (!clip || !rect.width || !rect.height) return;
    if (rect.left < clip.left - 1 || rect.right > clip.right + 1) {
      report(el, (el.id || el.className || el.tagName) + "「" + label + "」越界");
    }
    if (compare) lines.push({ el, rect, label, layer: el.closest(layers) });
  }
  function visible(el) {
    return el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  }
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  while (walker.nextNode()) {
    const text = walker.currentNode;
    const el = text.parentElement;
    const label = text.data.trim().slice(0, 12);
    if (!label || !visible(el) || el.closest("script, style, svg, select, textarea, [aria-hidden=true]")) continue;
    range.selectNodeContents(text);
    const clip = limits(el);
    // 只比较文字和数字，单独的箭头、星号等图标常用大字号居中绘制。
    const button = el.closest("button, a[role=button]");
    const box = button && /[\p{L}\p{N}]/u.test(label) ? button.getBoundingClientRect() : null;
    for (const rect of range.getClientRects()) {
      measure(el, rect, label, clip, true);
      if (box && rect.width && (rect.top < box.top - 2 || rect.bottom > box.bottom + 2)) {
        report(button, "「" + label + "」超出按钮高度");
      }
    }
  }
  const ctx = document.createElement("canvas").getContext("2d");
  const controls = "input, select, textarea, button, a[role=button], dialog[open], [role=dialog], .date-pop";
  for (const el of document.querySelectorAll(controls)) {
    if (!visible(el) || el.matches(".visually-hidden")) continue;
    const label = el.name || el.id || el.tagName;
    // 引导页的单位和记录训练的计时器有意嵌在输入框内。
    const field = el.matches("input[type=number], input[type=password], select, textarea") &&
      !el.closest(".guide-field, .mx-pill-dur");
    measure(el, el.getBoundingClientRect(), label, limits(el.parentElement), field);
    if (el.matches("input[type=number]") && el.value) {
      const style = getComputedStyle(el);
      ctx.font = style.font;
      const space = el.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
      if (ctx.measureText(el.value).width > space + 1) report(el, label + " 数值显示不全");
    }
  }
  lines.sort((a, b) => a.rect.top - b.rect.top);
  for (let i = 0; i < lines.length; i++) {
    const a = lines[i], r = a.rect;
    for (let j = i + 1; j < lines.length && lines[j].rect.top < r.bottom; j++) {
      const b = lines[j], s = b.rect;
      if (a.layer !== b.layer || a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const x = Math.min(r.right, s.right) - Math.max(r.left, s.left);
      const y = Math.min(r.bottom, s.bottom) - s.top;
      if (x > 2 && y > Math.min(r.height, s.height) * 0.35) {
        report(a.el, "「" + a.label + "」和「" + b.label + "」重叠");
      }
    }
  }
  if (first) first.scrollIntoView({ block: "center", behavior: "instant" });
  return [...problems];
}

async function gestures(page) {
  const cdp = await page.context().newCDPSession(page);
  async function swipe(selector, dx) {
    const target = page.locator(selector).first();
    await target.evaluate(el => el.scrollIntoView({ block: "center", behavior: "instant" }));
    const rect = await target.boundingBox();
    const x = rect.x + (rect.width - dx) / 2, y = rect.y + rect.height / 2;
    for (let i = 0; i <= 6; i++) {
      await cdp.send("Input.dispatchTouchEvent", {
        type: i ? "touchMove" : "touchStart", touchPoints: [{ x: x + dx * i / 6, y }],
      });
    }
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  }
  await page.setViewportSize({ width: 369, height: 822 });
  await page.goto(origin);
  await page.evaluate(inspect, 144);
  await page.mouse.wheel(0, 150);
  await page.waitForFunction(() => window.scrollY > 0);
  // 用超宽子元素验证全局防线，即使卡片都能自行换行也必须保持视口固定。
  const excess = await page.evaluate(() => {
    const wide = document.createElement("div");
    wide.style.width = "150vw";
    wide.style.height = "1px";
    document.querySelector("main").append(wide);
    return document.documentElement.scrollWidth - document.documentElement.clientWidth;
  });
  assert.equal(excess, 0, "超宽内容撑大了页面");
  await swipe(".hm-hero", -120);
  assert.equal(await page.evaluate(() => visualViewport.pageLeft), 0, "页面不应随手势横移");
  await swipe(".hm-plans-row", -120);
  await page.waitForFunction(() => document.querySelector(".hm-plans-row").scrollLeft > 0);
  assert.equal(await page.evaluate(() => visualViewport.pageLeft), 0, "计划横滑不应带动页面");
  const previous = await page.locator(".week-arrow").first().getAttribute("href");
  await swipe(".week-strip", 120);
  await page.waitForURL(origin + previous);
  const date = new URL(previous, origin).searchParams.get("date");
  assert.equal(await page.locator("#home-body").getAttribute("data-ctx-date"), date);
  await page.goto(origin + "/diary");
  await page.evaluate(inspect, 144);
  const week = await page.locator(".md-week").getAttribute("data-prev-week");
  await swipe(".md-week", 120);
  await page.waitForURL(origin + week);
  assert.equal(await page.locator("#diary-day").getAttribute("data-ctx-date"), date);
  await page.goto(origin + "/exercise");
  await page.evaluate(inspect, 144);
  await swipe(".mx-week", 120);
  await page.locator("#mx-week[data-next-week]").waitFor();
  for (const url of ["/exercise", "/weight", "/plans"]) {
    await page.goto(origin + url);
    await page.evaluate(inspect, 144);
    await swipe(url === "/plans" ? ".pcal" : ".month-grid", 120);
    await page.locator("[data-swipe-month][data-swipe-next]").waitFor();
    assert.equal(await page.evaluate(() => visualViewport.pageLeft), 0, url + " 切月时页面横移");
  }
  await page.goto(origin + "/exercise/workout/new?day=1");
  await page.evaluate(inspect, 144);
  await swipe("tr[data-tick-row]", -80);
  await page.locator("tr.is-swiped").first().waitFor();
  console.log("纵向滚动、计划横滑、首页/饮食/运动切周、运动/体重/计划切月、训练组左滑正常");
}

async function main() {
  const pw = playwright();
  if (!pw || !fs.existsSync(pw.chromium.executablePath())) {
    console.error("未找到本地 Playwright 或 Chromium，无法运行手机布局检查。");
    process.exitCode = 77;
    return;
  }
  const browser = await pw.chromium.launch({ args: ["--disable-gpu"] });
  let output = screenshots, failed = 0;
  try {
    const page = await browser.newPage({ isMobile: true, hasTouch: true, locale: "zh-CN" });
    page.setDefaultTimeout(20000);
    await page.route("**/*", offline);
    const cases = scenarios(pages);
    assert.equal(new Set(cases.map(s => s.name)).size, cases.length, "场景名重复");
    const dialogs = new Set(), opened = new Set();
    for (const scenario of cases) {
      for (const width of widths) {
        await page.setViewportSize({ width, height: 822 });
        try {
          await openScenario(page, scenario);
        } catch (err) {
          throw new Error(scenario.name + " " + width + "px 场景未打开", { cause: err });
        }
        const panels = await page.evaluate(() => [...document.querySelectorAll("dialog, [role=dialog]")]
          .map(el => [el.id || el.className, el.checkVisibility({ opacityProperty: true, visibilityProperty: true })]));
        for (const [key, visible] of panels) {
          dialogs.add(key);
          if (visible) opened.add(key);
        }
        assert(await page.evaluate(() => !!window.htmx && [...document.querySelectorAll('link[rel="stylesheet"]')]
          .every(link => link.sheet)), "静态资源未加载完整");
        for (const scale of scales) {
          const problems = await page.evaluate(inspect, scale);
          const name = `${scenario.name.replace(/[^\w-]+/g, "-")}-${width}-${scale}`;
          if (problems.length) {
            console.log(name, problems.join("，"));
            failed++;
          }
          if (screenshots || problems.length) {
            output ||= fs.mkdtempSync(path.join(os.tmpdir(), "fitlog-shots-"));
            // Chromium 截整页时会重置移动端的文字缩放，保留真实视口。
            await page.screenshot({ path: path.join(output, name + ".png"), animations: "disabled" });
          }
        }
      }
    }
    assert.deepEqual(opened, dialogs, "存在未经打开检查的弹窗或抽屉");
    console.log(`检查 ${cases.length} 个场景，含 ${opened.size} 个弹窗或抽屉`);
    console.log(`布局检查 ${cases.length * widths.length * scales.length} 组，异常 ${failed} 组`);
    if (output) console.log("截图目录", output);
    if (failed) process.exitCode = 1;
    await gestures(page);
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
