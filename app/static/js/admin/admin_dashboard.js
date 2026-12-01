let dashboardCharts = [];

function destroyDashboardCharts() {
  dashboardCharts.forEach((chart) => chart.destroy());
  dashboardCharts = [];
}

function initializeDashboard() {
  const dataEl = document.getElementById("dashboardChartsData");
  if (!dataEl) return;
  if (!window.Chart) {
    console.error("Chart.js is unavailable; dashboard charts were not rendered.");
    return;
  }

  let labels = [];
  let growthData = [];
  let ownerData = [];

  try {
    labels = JSON.parse(dataEl.dataset.labels || "[]");
    growthData = JSON.parse(dataEl.dataset.growth || "[]");
    ownerData = JSON.parse(dataEl.dataset.owners || "[]");
  } catch (err) {
    console.error("Invalid dashboard chart data.", err);
    return;
  }

  document.querySelectorAll(".bc-progress-fill").forEach(function (bar) {
    const raw = parseFloat(bar.dataset.width);
    const MAX_BAR_WIDTH = 85; // Industry-style visual ceiling para hindi sumasagad sa dulo
    const MIN_NON_ZERO_WIDTH = 8; // Kita pa rin kahit maliit ang count (> 0)

    if (!Number.isFinite(raw) || raw <= 0) {
      bar.style.width = "0%";
      return;
    }

    const scaled = (raw / 100) * MAX_BAR_WIDTH;
    const finalWidth = Math.max(MIN_NON_ZERO_WIDTH, Math.min(MAX_BAR_WIDTH, scaled));
    bar.style.width = `${finalWidth.toFixed(1)}%`;
  });

  const growthCanvas = document.getElementById("userGrowthChart");
  if (growthCanvas) {
    dashboardCharts.push(new Chart(growthCanvas, {
      type: "line",
      data: {
        labels: labels,
        datasets: [
          {
            label: "Registered users",
            data: growthData,
            borderColor: "#4f46e5",
            backgroundColor: "rgba(79, 70, 229, 0.08)",
            borderWidth: 2,
            tension: 0.25,
            pointRadius: 3,
            fill: false,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
        },
        scales: {
          x: {
            grid: { display: false },
          },
          y: {
            beginAtZero: true,
            ticks: { precision: 0 },
            grid: { color: "#f1f5f9" },
          },
        },
      },
    }));
  }

  const regCanvas = document.getElementById("storeRegistrationsChart");
  if (regCanvas) {
    const barColors = ownerData.map((_, idx) =>
      idx === ownerData.length - 1 ? "#4f46e5" : "#c7d2fe"
    );

    dashboardCharts.push(new Chart(regCanvas, {
      type: "bar",
      data: {
        labels: labels,
        datasets: [
          {
            label: "Owner accounts",
            data: ownerData,
            backgroundColor: barColors,
            borderRadius: 4,
            maxBarThickness: 24,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
        },
        scales: {
          x: {
            grid: { display: false },
          },
          y: {
            beginAtZero: true,
            ticks: { precision: 0 },
            grid: { color: "#f1f5f9" },
          },
        },
      },
    }));
  }
}

document.addEventListener("admin:before-content-update", destroyDashboardCharts);
document.addEventListener("DOMContentLoaded", initializeDashboard);
document.addEventListener("admin:content-updated", initializeDashboard);