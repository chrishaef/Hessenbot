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

  function tickColor() {
    return (
      getComputedStyle(document.documentElement)
        .getPropertyValue("--text-secondary")
        .trim() || "#6c757d"
    );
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
                backgroundColor: "rgba(46, 125, 94, 0.65)",
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: legend },
            scales: {
              x: { ticks: { color: ticks }, grid: { color: gridColor } },
              y: { ticks: { color: ticks }, grid: { color: gridColor }, beginAtZero: true },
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
        return {
          type: "doughnut",
          data: {
            labels: data.dmDeliveryLabels || [],
            datasets: [
              {
                data: data.dmDeliveryValues,
                backgroundColor: [
                  "rgba(25, 135, 84, 0.85)",
                  "rgba(220, 53, 69, 0.85)",
                  "rgba(255, 193, 7, 0.85)",
                ],
                borderWidth: 0,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            layout: { padding: 4 },
            plugins: { legend: { display: false } },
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
