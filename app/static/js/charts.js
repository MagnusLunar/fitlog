// 热量账本 图表：把页面里的 <canvas data-chart="数据脚本的 id"> 渲染成 Chart.js 图表。
//
// 数据由服务端算好，放在 <script type="application/json"> 里，格式：
//   { labels: ["2026-11-01", ...], unit: "kg", stacked: false, compact: false,
//     series: [{ label, data: [数字或 null], type: "line" | "bar",
//                slot: 1-8（配色槽位；0 = 中性色，用于目标线和趋势线）,
//                points: 是否画数据点, dash: 是否虚线（目标 / 上限参考线）,
//                inScale: 参考线是否计入纵轴范围（默认计入）,
//                area: 折线下方是否铺一层淡色, thin: 细线（趋势线）,
//                endLabel: 是否在最后一个点旁标出数值, stack: 堆叠分组 }],
//     allTicks: 横轴每个标签都显示（标签少、且不是日期时用）,
//     dayTicks: 日期横轴每天都标，只写几号（第一天和每月 1 号写"月/日"），用于半宽卡片里的两周图,
//     divider: { index, label }：在第 index 个标签的左侧画一条竖直分界线（如"本期"从这里开始） }
// 系列的 soft: true 表示用淡色画（用来和主系列对比的"上期"）。
// 柱状系列的 tones: ["", "hi", "over", ...] 逐根标记：hi = 高亮（今天 / 本周），over = 超标；
//   颜色取自图表外层 .viz-root 上的 --tone-base / --tone-hi / --tone-over（没定义时用槽位色和超标色）。
// 这里只负责画，不做任何计算。颜色取自 .viz-root 上的 CSS 变量（浅色 / 深色各一套）。
(function () {
  "use strict";
  if (!window.Chart) return;

  var Chart = window.Chart;
  var built = new Map(); // canvas → Chart 实例

  Chart.defaults.font.family = '"Nunito", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", system-ui, sans-serif';
  Chart.defaults.font.weight = 600;
  Chart.defaults.font.size = 12;

  function cssVar(el, name) {
    return getComputedStyle(el).getPropertyValue(name).trim();
  }

  function readTheme(root) {
    return {
      surface: cssVar(root, "--viz-surface"),
      text: cssVar(root, "--viz-text"),
      secondary: cssVar(root, "--viz-text-secondary"),
      muted: cssVar(root, "--viz-muted"),
      grid: cssVar(root, "--viz-grid"),
      axis: cssVar(root, "--viz-axis"),
      series: [1, 2, 3, 4, 5, 6, 7, 8].map(function (i) { return cssVar(root, "--series-" + i); }),
      toneBase: cssVar(root, "--tone-base"), toneHi: cssVar(root, "--tone-hi"), toneOver: cssVar(root, "--tone-over")
    };
  }

  function shortDate(label) {
    // "2026-11-05" → "11/5"
    var m = /^\d{4}-(\d{2})-(\d{2})$/.exec(label);
    return m ? Number(m[1]) + "/" + Number(m[2]) : label;
  }

  var WEEKDAYS = "日一二三四五六";
  function longDate(label) {
    // "2026-11-05" → "11 月 5 日 周四"
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(label);
    if (!m) return label;
    var day = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    return Number(m[2]) + " 月 " + Number(m[3]) + " 日 周" + WEEKDAYS[day.getDay()];
  }

  function formatValue(value) {
    if (value === null || value === undefined) return "";
    var rounded = Math.round(value * 10) / 10;
    return rounded.toLocaleString("en-US");
  }

  function withAlpha(hex, alpha) {
    var m = /^#([0-9a-f]{6})$/i.exec(hex);
    if (!m) return hex;
    var n = parseInt(m[1], 16);
    return "rgba(" + (n >> 16) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + alpha + ")";
  }

  // 悬停时的竖直参考线（折线图）
  var crosshair = {
    id: "fitlogCrosshair",
    afterDatasetsDraw: function (chart) {
      if (!chart.options.plugins.fitlogCrosshair || !chart.options.plugins.fitlogCrosshair.enabled) return;
      var active = chart.tooltip && chart.tooltip.getActiveElements ? chart.tooltip.getActiveElements() : [];
      if (!active.length) return;
      var x = active[0].element.x;
      var area = chart.chartArea;
      var ctx = chart.ctx;
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(x, area.top);
      ctx.lineTo(x, area.bottom);
      ctx.lineWidth = 1;
      ctx.strokeStyle = chart.options.plugins.fitlogCrosshair.color;
      ctx.stroke();
      ctx.restore();
    }
  };

  // 参考线（目标 / 上限）：横贯整个绘图区的虚线。
  // 不用折线数据集来画，因为折线只连到首尾两个数据点的中心，周期只有一天时还画不出来。
  var referenceLines = {
    id: "fitlogReferenceLines",
    afterDatasetsDraw: function (chart) {
      var area = chart.chartArea;
      var ctx = chart.ctx;
      chart.data.datasets.forEach(function (dataset, index) {
        if (dataset.fitlogReference === undefined || !chart.isDatasetVisible(index)) return;
        var y = chart.scales.y.getPixelForValue(dataset.fitlogReference);
        if (y < area.top || y > area.bottom) return;
        ctx.save();
        ctx.beginPath();
        ctx.setLineDash([5, 4]);
        ctx.moveTo(area.left, y);
        ctx.lineTo(area.right, y);
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = dataset.backgroundColor;
        ctx.stroke();
        ctx.restore();
      });
    }
  };

  // 分界线：在某个标签的左侧画一条竖直虚线并写上说明（周期回顾里区分上期 / 本期）
  var divider = {
    id: "fitlogDivider",
    beforeDatasetsDraw: function (chart) {
      var opts = chart.options.plugins.fitlogDivider;
      if (!opts || opts.index === undefined || opts.index === null) return;
      var scale = chart.scales.x;
      var index = opts.index;
      if (index <= 0 || index >= chart.data.labels.length) return;
      var x = (scale.getPixelForValue(index - 1) + scale.getPixelForValue(index)) / 2;
      var area = chart.chartArea;
      var ctx = chart.ctx;
      ctx.save();
      ctx.beginPath();
      ctx.setLineDash([3, 3]);
      ctx.moveTo(x, area.top);
      ctx.lineTo(x, area.bottom);
      ctx.lineWidth = 1;
      ctx.strokeStyle = opts.color;
      ctx.stroke();
      if (opts.label) {
        ctx.font = "11px " + Chart.defaults.font.family;
        ctx.fillStyle = opts.textColor;
        ctx.fillText(opts.label, x + 6, area.top + 10);
      }
      ctx.restore();
    }
  };

  // 在折线的最后一个数据点旁标出数值（只对 endLabel 的系列）
  var endLabels = {
    id: "fitlogEndLabels",
    afterDatasetsDraw: function (chart) {
      var ctx = chart.ctx;
      var area = chart.chartArea;
      chart.data.datasets.forEach(function (dataset, index) {
        if (!dataset.fitlogEndLabel || !chart.isDatasetVisible(index)) return;
        var meta = chart.getDatasetMeta(index);
        for (var i = dataset.data.length - 1; i >= 0; i--) {
          if (dataset.data[i] === null || dataset.data[i] === undefined) continue;
          var point = meta.data[i];
          var text = formatValue(dataset.data[i]);
          var fontSize = (chart.options.plugins.fitlogEndLabels && chart.options.plugins.fitlogEndLabels.fontSize) || 12;
          ctx.save();
          ctx.font = "600 " + fontSize + "px " + Chart.defaults.font.family;
          ctx.fillStyle = chart.options.plugins.fitlogEndLabels.color;
          var width = ctx.measureText(text).width;
          // 放在点的上方；贴近右边缘时向左收，贴近上边缘时放到下方
          var x = Math.min(point.x - width / 2, area.right - width);
          var y = point.y - 10 < area.top + 10 ? point.y + 20 : point.y - 10;
          ctx.fillText(text, Math.max(area.left, x), y);
          ctx.restore();
          break;
        }
      });
    }
  };

  // 图例里参考线的标记：一小段虚线（16 × 8 的小画布）
  var dashMarkers = {};
  function dashMarker(color) {
    if (dashMarkers[color]) return dashMarkers[color];
    var c = document.createElement("canvas");
    c.width = 16; c.height = 8;   // Chart.js 按画布本身的宽高画图例标记
    var ctx = c.getContext("2d");
    ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.setLineDash([4, 3]);
    ctx.beginPath(); ctx.moveTo(0, 4); ctx.lineTo(16, 4); ctx.stroke();
    dashMarkers[color] = c;
    return c;
  }

  function isMobileViewport() {
    return !!(window.matchMedia && window.matchMedia("(max-width: 640px)").matches);
  }

  function buildDatasets(spec, theme, canvas, isMobile) {
    var dense = spec.labels.length > 120;
    return spec.series.map(function (s) {
      var color = s.slot ? theme.series[s.slot - 1] : theme.secondary;
      if (!s.slot && s.dash) {
        // 参考线：数据集只用来提供图例和（可选的）坐标范围，线由 referenceLines 插件画
        var first = s.data.filter(function (v) { return v !== null; })[0];
        var inScale = s.inScale !== false;
        return {
          type: "line", label: s.label, fitlogReference: first,
          data: inScale ? s.data : s.data.map(function () { return null; }),
          borderColor: color, backgroundColor: color, borderWidth: 0,
          pointRadius: 0, pointHoverRadius: 0, order: 1, pointStyle: "line"
        };
      }
      if (s.type === "bar") {
        if (s.soft) color = withAlpha(s.slot ? color : theme.muted, 0.38);
        if (s.tones) {
          var base = theme.toneBase || color, hi = theme.toneHi || color, over = theme.toneOver || theme.series[1];
          color = s.tones.map(function (t) { return t === "hi" ? hi : (t === "over" ? over : base); });
        }
        return {
          type: "bar", label: s.label, data: s.data, stack: s.stack,
          backgroundColor: color, hoverBackgroundColor: color,
          // 相邻柱 / 堆叠段之间留出与背景同色的细缝，而不是描边
          borderColor: theme.surface, borderWidth: spec.stacked ? 1 : 0,
          borderRadius: spec.stacked ? 6 : 999, borderSkipped: spec.stacked ? "start" : false,
          maxBarThickness: isMobile ? 14 : 22, categoryPercentage: 0.78, barPercentage: 0.82, order: 2
        };
      }
      if (s.thin) {
        return {
          type: "line", label: s.label, data: s.data, borderColor: color, backgroundColor: color,
          borderWidth: 1.5, pointRadius: 0, pointHoverRadius: 0, spanGaps: true, tension: 0, order: 1,
          pointStyle: "line"
        };
      }
      var fill = false;
      if (s.area) {
        fill = { target: "start" };
      }
      return {
        type: "line", label: s.label, data: s.data, fitlogEndLabel: !!s.endLabel,
        borderColor: color,
        backgroundColor: s.area ? function (context) {
          var area = context.chart.chartArea;
          if (!area) return withAlpha(color, 0.1);
          var gradient = context.chart.ctx.createLinearGradient(0, area.top, 0, area.bottom);
          gradient.addColorStop(0, withAlpha(color, 0.24));
          gradient.addColorStop(1, withAlpha(color, 0.01));
          return gradient;
        } : color,
        fill: fill,
        borderWidth: isMobile ? 2.2 : 3, borderCapStyle: "round", borderJoinStyle: "round",
        pointRadius: s.points ? (dense ? (isMobile ? 1.5 : 2) : (isMobile ? 2.5 : 4)) : 0,
        pointHoverRadius: s.points ? (isMobile ? 4.5 : 6) : 4,
        pointBackgroundColor: color,
        pointBorderColor: theme.surface,
        pointBorderWidth: s.points && !dense ? (isMobile ? 1.5 : 2) : 0,
        spanGaps: true, tension: 0.35, cubicInterpolationMode: "monotone", order: 1
      };
    });
  }

  function build(canvas) {
    var source = document.getElementById(canvas.getAttribute("data-chart"));
    var root = canvas.closest(".viz-root") || document.body;
    if (!source) return;
    var spec;
    try { spec = JSON.parse(source.textContent); } catch (err) { return; }
    var theme = readTheme(root);
    var hasBar = spec.series.some(function (s) { return s.type === "bar"; });
    var unit = spec.unit || "";
    var compact = !!spec.compact;
    var isMobile = isMobileViewport();
    var tickFont = isMobile ? { size: 10 } : undefined;

    var chart = new Chart(canvas, {
      data: { labels: spec.labels, datasets: buildDatasets(spec, theme, canvas, isMobile) },
      plugins: [divider, crosshair, referenceLines, endLabels],
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        layout: { padding: { top: compact ? 6 : (isMobile ? 12 : 18), right: isMobile ? 4 : 6 } },
        interaction: { mode: "index", intersect: false },
        plugins: {
          fitlogCrosshair: { enabled: !hasBar, color: theme.axis },
          fitlogEndLabels: { color: theme.text, fontSize: isMobile ? 10 : 12 },
          fitlogDivider: {
            index: spec.divider ? spec.divider.index : null, label: spec.divider ? spec.divider.label : "",
            color: theme.axis, textColor: theme.muted
          },
          legend: {
            display: !compact && spec.series.length > 1,
            position: "bottom", align: "start",
            labels: {
              color: theme.secondary, usePointStyle: true,
              font: tickFont,
              boxWidth: isMobile ? 7 : 8, boxHeight: isMobile ? 7 : 8, padding: isMobile ? 10 : 16,
              // 图例按数据的给定顺序排（默认会按绘制层次排，目标线会跑到最前面）
              sort: function (a, b) { return a.datasetIndex - b.datasetIndex; },
              // 参考线（目标 / 上限）：图例画一小段虚线；线不在当前纵轴范围内（没画出来）时图例也不显示
              generateLabels: function (chart) {
                var items = Chart.defaults.plugins.legend.labels.generateLabels(chart);
                var scale = chart.scales.y;
                return items.filter(function (item) {
                  var ds = chart.data.datasets[item.datasetIndex];
                  if (ds.fitlogReference === undefined) return true;
                  if (ds.fitlogReference === null || (scale && (ds.fitlogReference < scale.min || ds.fitlogReference > scale.max))) return false;
                  item.pointStyle = dashMarker(ds.backgroundColor);
                  return true;
                });
              }
            }
          },
          tooltip: {
            backgroundColor: theme.text, titleColor: theme.surface, bodyColor: theme.surface,
            padding: isMobile ? 8 : 10, cornerRadius: 12, boxPadding: 4, usePointStyle: true, displayColors: !compact,
            filter: function (item) { return item.parsed.y !== null && !item.dataset.fitlogReference; },
            callbacks: {
              title: function (items) { return items.length ? longDate(items[0].label) : ""; },
              label: function (item) {
                return " " + item.dataset.label + "：" + formatValue(item.parsed.y) + (unit ? " " + unit : "");
              }
            }
          }
        },
        scales: {
          x: {
            stacked: !!spec.stacked,
            grid: { display: false },
            border: { display: false },
            ticks: {
              color: theme.muted, font: tickFont, maxRotation: 0,
              autoSkip: isMobile ? true : !(spec.allTicks || spec.dayTicks),
              maxTicksLimit: isMobile ? (compact ? 4 : 7) : ((spec.allTicks || spec.dayTicks) ? 60 : (compact ? 4 : 8)),
              callback: function (value, index) {
                var label = this.getLabelForValue(value);
                if (!spec.dayTicks) return shortDate(label);
                // 每天都标：只写几号，第一天和每月 1 号写成"月/日"
                var m = /^\d{4}-(\d{2})-(\d{2})$/.exec(label);
                if (!m) return label;
                return (index === 0 || m[2] === "01") ? shortDate(label) : String(Number(m[2]));
              }
            }
          },
          y: {
            stacked: !!spec.stacked,
            beginAtZero: hasBar,          // 柱状图必须从 0 开始；折线图贴近数据范围
            grace: hasBar ? 0 : "12%",
            grid: { display: false },     // 不画网格线（便当盒风格）
            border: { display: false },
            ticks: {
              color: theme.muted, font: tickFont,
              maxTicksLimit: compact ? 4 : (isMobile ? 4 : 6),
              padding: isMobile ? 4 : 6,
              callback: function (value) { return formatValue(value); }
            }
          }
        }
      }
    });
    built.set(canvas, chart);
  }

  function refresh(rebuildAll) {
    built.forEach(function (chart, canvas) {
      if (rebuildAll || !document.body.contains(canvas)) {
        chart.destroy();
        built.delete(canvas);
      }
    });
    document.querySelectorAll("canvas[data-chart]").forEach(function (canvas) {
      if (canvas.closest && canvas.closest("details:not([open])")) return;
      if (canvas.offsetParent === null) return;
      if (!built.has(canvas)) build(canvas);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { refresh(false); });
  } else {
    refresh(false);
  }
  // 折叠的 <details> 展开后：首次渲染里面的图表，已渲染过的按新容器宽度 resize
  document.addEventListener("toggle", function (evt) {
    var d = evt.target;
    if (!(d instanceof HTMLElement) || d.tagName !== "DETAILS" || !d.open) return;
    d.querySelectorAll("canvas[data-chart]").forEach(function (canvas) {
      if (canvas.closest("details:not([open])")) return;
      var chart = built.get(canvas);
      if (chart) chart.resize();
      else build(canvas);
    });
  }, true);
  // HTMX 局部刷新后，新出现的 canvas 需要重新画
  document.addEventListener("htmx:afterSettle", function () { refresh(false); });
  // 系统切换浅色 / 深色或跨手机宽度断点时重绘
  if (window.matchMedia) {
    var onChange = function () { refresh(true); };
    ["(prefers-color-scheme: dark)", "(max-width: 640px)"].forEach(function (q) {
      var media = window.matchMedia(q);
      if (media.addEventListener) media.addEventListener("change", onChange);
      else if (media.addListener) media.addListener(onChange);
    });
  }
})();
