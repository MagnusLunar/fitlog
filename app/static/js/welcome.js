(function () {
  "use strict";
  const error = document.querySelector(".welcome-error");
  const decline = document.querySelector(".welcome-decline");
  if (decline) {
    decline.addEventListener("click", function () {
      if (typeof window.FitlogApp?.exitApp === "function") window.FitlogApp.exitApp();
      else error.hidden = false;
    });
    return;
  }

  const form = document.getElementById("guide");
  const steps = form.querySelectorAll(".guide-step");
  const dots = form.querySelectorAll(".guide-progress span");
  const back = document.getElementById("guide-back");
  const next = document.getElementById("guide-next");
  let step = 0;

  function showStep(index) {
    step = index;
    steps.forEach((el, i) => { el.hidden = i !== step; });
    dots.forEach((el, i) => {
      if (i === step) el.setAttribute("aria-current", "step");
      else el.removeAttribute("aria-current");
    });
    error.hidden = true;
    back.disabled = step === 0;
    next.textContent = step === 3 ? "保存并开始" : "下一步";
    form.querySelector(".welcome-scroll").scrollTop = 0;
  }

  function showError(message) {
    error.textContent = message;
    error.hidden = false;
  }

  back.addEventListener("click", () => showStep(step - 1));
  form.addEventListener("input", () => {
    error.hidden = true;
    const link = form.querySelector("[data-guide-link]");
    link.hidden = !form.elements.body_fat_pct.value || !!form.elements.manual_bmr.value;
    form.elements.link_fat.disabled = link.hidden;
  });
  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (next.disabled) return;
    const invalid = steps[step].querySelector("input:invalid");
    if (invalid) {
      const section = invalid.closest("details");
      if (section) section.open = true;
      invalid.focus();
      if (invalid.type === "radio") showError(step === 0 ? "请选择性别" : "请选择日常活动量");
      else {
        const label = invalid.closest("label").firstChild.textContent.trim();
        const kind = invalid.name === "birth_year" ? "整数" : "数字";
        showError("请填写" + label + "（" + invalid.min + " 到 " + invalid.max + " 之间的" + kind + "）");
      }
      return;
    }
    if (step < 2) {
      showStep(step + 1);
      return;
    }

    const saving = step === 3;
    next.disabled = back.disabled = true;
    try {
      const response = await fetch(saving ? form.action : "/welcome/recommend", {
        method: "POST", body: new FormData(form), redirect: "manual"
      });
      if (response.type === "opaqueredirect") {
        window.location.replace("/");
        return;
      }
      const result = await response.json();
      if (!response.ok) {
        showError(result.error || "提交失败，请重试。");
        return;
      }
      for (const input of steps[3].querySelectorAll("input")) input.value = result[input.name];
      document.getElementById("guide-note").textContent = result.note;
      showStep(3);
    } catch {
      showError("暂时无法连接热量账本，请重试。");
    } finally {
      next.disabled = back.disabled = false;
    }
  });
})();
