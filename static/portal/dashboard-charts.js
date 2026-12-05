(function () {
  function readChartData() {
    var el = document.getElementById("dash-chart-data");
    if (!el || !el.textContent) {
      return {
        cmdLabels: [],
        cmdValues: [],
        activityLabels: [],
        activityValues: [],
        dmDeliveryLabels: [],
        dmDeliveryValues: [],
      };
    }
    try {
      return JSON.parse(el.textContent);
    } catch (e) {
      console.error("dashboard-charts: invalid JSON", e);
      return {
        cmdLabels: [],
        cmdValues: [],
        activityLabels: [],
        activityValues: [],
        dmDeliveryLabels: [],
        dmDeliveryValues: [],
      };
    }
  }

  function cssVar(name, fallback) {
    return (
      getComputedStyle(document.documentElement).getPropertyValue(name).trim() ||
      fallback
    );
  }

  function tickColor() {
    return cssVar("--text-secondary", "#6c757d");
  }

  function cardSurfaceColor() {
    return cssVar("--card-bg", "#161d24");
  }

  function cmdBarFill(context) {
    var chart = context.chart;
    var area = chart.chartArea;
    var ctx = chart.ctx;
    if (!area) return "rgba(16, 185, 129, 0.7)";
    var g = ctx.createLinearGradient(0, area.bottom, 0, area.top);
    g.addColorStop(0, "rgba(5, 150, 105, 0.22)");
    g.addColorStop(0.45, "rgba(16, 185, 129, 0.7)");
    g.addColorStop(1, "rgba(103, 234, 148, 0.98)");
    return g;
  }

  function modernTooltip() {
    var dark =
      document.documentElement.getAttribute("data-bs-theme") !== "light";
    return {
      backgroundColor: dark ? "rgba(15, 20, 25, 0.94)" : "rgba(255, 255, 255, 0.96)",
      titleColor: dark ? "#f0f2f4" : "#212529",
      bodyColor: dark ? "#adb5bd" : "#495057",
      borderColor: "rgba(16, 185, 129, 0.4)",
      borderWidth: 1,
      cornerRadius: 8,
      padding: 10,
      displayColors: true,
      boxPadding: 4,
      titleFont: { size: 12, weight: "600" },
      bodyFont: { size: 12 },
    };
  }

  function integerTick(value) {
    if (typeof value === "number" && Number.isInteger(value)) return value;
    if (typeof value === "string" && value.indexOf(".") === -1) return value;
    return null;
  }

  function emptyData() {
    return {
      cmdLabels: [],
      cmdValues: [],
      activityLabels: [],
      activityValues: [],
      dmDeliveryLabels: [],
      dmDeliveryValues: [],
    };
  }

  function destroyChart(canvas) {
    var chart = canvas && Chart.getChart(canvas);
    if (chart) chart.destroy();
  }

  function sync(chartData) {
    if (typeof Chart === "undefined") {
      console.warn("dashboard-charts: Chart.js not loaded");
      return;
    }
    var data = chartData || emptyData();
    var gridColor = "rgba(128,128,128,0.15)";
    var ticks = tickColor();
    var legend = { labels: { color: ticks } };
    var softGrid = "rgba(128,128,128,0.05)";
    var axisFont = { size: 11 };
    var pairAnim = { duration: 650, easing: "easeOutQuart" };

    function upsert(id, hasData, makeConfig, apply) {
      var el = document.getElementById(id);
      if (!el) return;
      var existing = Chart.getChart(el);
      if (!hasData) {
        destroyChart(el);
        return;
      }
      if (existing) {
        apply(existing);
        existing.update();
      } else {
        new Chart(el, makeConfig());
      }
    }

    upsert(
      "cmdChart",
      !!(data.cmdLabels && data.cmdLabels.length),
      function () {
        return {
          type: "bar",
          data: {
            labels: data.cmdLabels,
            datasets: [
              {
                label: "Befehle",
                data: data.cmdValues,
                backgroundColor: cmdBarFill,
                borderRadius: { topLeft: 8, topRight: 8, bottomLeft: 2, bottomRight: 2 },
                borderSkipped: false,
                maxBarThickness: 22,
                categoryPercentage: 0.58,
                barPercentage: 0.72,
                hoverBackgroundColor: "rgba(103, 234, 148, 0.98)",
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: pairAnim,
            plugins: {
              legend: {
                labels: {
                  color: ticks,
                  boxWidth: 10,
                  boxHeight: 10,
                  font: { size: 11 },
                  padding: 10,
                },
              },
              tooltip: modernTooltip(),
            },
            scales: {
              x: {
                ticks: {
                  color: ticks,
                  font: axisFont,
                  maxRotation: 45,
                  minRotation: 0,
                },
                grid: { display: false, drawBorder: false },
                border: { display: false },
              },
              y: {
                beginAtZero: true,
                ticks: {
                  color: ticks,
                  font: axisFont,
                  precision: 0,
                  callback: integerTick,
                },
                grid: {
                  color: softGrid,
                  drawTicks: false,
                  lineWidth: 1,
                },
                border: { display: false },
              },
            },
          },
        };
      },
      function (chart) {
        chart.data.labels = data.cmdLabels;
        chart.data.datasets[0].data = data.cmdValues;
      }
    );

    upsert(
      "dmDeliveryChart",
      !!(
        data.dmDeliveryValues &&
        data.dmDeliveryValues.some(function (v) {
          return v > 0;
        })
      ),
      function () {
        var surface = cardSurfaceColor();
        return {
          type: "doughnut",
          data: {
            labels: data.dmDeliveryLabels || [],
            datasets: [
              {
                data: data.dmDeliveryValues,
                backgroundColor: [
                  "rgba(16, 185, 129, 0.88)",
                  "rgba(239, 68, 68, 0.82)",
                  "rgba(245, 158, 11, 0.85)",
                ],
                hoverBackgroundColor: [
                  "rgba(103, 234, 148, 0.95)",
                  "rgba(248, 113, 113, 0.92)",
                  "rgba(251, 191, 36, 0.92)",
                ],
                borderWidth: 3,
                borderColor: surface,
                hoverBorderColor: surface,
                borderRadius: 4,
                spacing: 2,
                hoverOffset: 5,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            cutout: "68%",
            animation: pairAnim,
            layout: { padding: 6 },
            plugins: {
              legend: { display: false },
              tooltip: modernTooltip(),
            },
          },
        };
      },
      function (chart) {
        chart.data.datasets[0].data = data.dmDeliveryValues;
      }
    );

    upsert(
      "activityChart",
      !!(data.activityLabels && data.activityLabels.length),
      function () {
        return {
          type: "line",
          data: {
            labels: data.activityLabels,
            datasets: [
              {
                label: "Log-Zeilen / Stunde",
                data: data.activityValues,
                borderColor: "rgba(46, 125, 94, 1)",
                backgroundColor: "rgba(46, 125, 94, 0.15)",
                fill: true,
                tension: 0.25,
                pointRadius: 2,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: legend },
            scales: {
              x: {
                ticks: { color: ticks, maxRotation: 45, minRotation: 0 },
                grid: { color: gridColor },
              },
              y: { ticks: { color: ticks }, grid: { color: gridColor }, beginAtZero: true },
            },
          },
        };
      },
      function (chart) {
        chart.data.labels = data.activityLabels;
        chart.data.datasets[0].data = data.activityValues;
      }
    );
  }

  window.hessenbotCharts = {
    sync: sync,
    destroyIn: function (root) {
      if (typeof Chart === "undefined" || !root) return;
      root.querySelectorAll("canvas").forEach(destroyChart);
    },
  };

  function initCharts() {
    sync(readChartData());
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initCharts);
  } else {
    initCharts();
  }
})();
