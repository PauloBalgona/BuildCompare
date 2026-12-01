function initializeUserEdit() {
  const mainRoleSelect = document.getElementById("ueRoleSelect");
  const rbacRoleSelect = document.getElementById("ueRbacRoleSelect");
  const permRows = document.querySelectorAll(".bc-ue-perm-row");

  const ROLE_PERMISSIONS = {
    customer: {
      browse: true,
      canvass: true,
      quotations: true,
      orders: true,
      profile: true,
      store: false,
      feedback: true,
    },
    owner: {
      browse: true,
      canvass: true,
      quotations: true,
      orders: true,
      profile: true,
      store: true,
      feedback: true,
    },
    staff: {
      browse: true,
      canvass: true,
      quotations: true,
      orders: true,
      profile: true,
      store: true,
      feedback: false,
    },
    delivery: {
      browse: true,
      canvass: false,
      quotations: false,
      orders: true,
      profile: true,
      store: false,
      feedback: false,
    },
    admin: {
      browse: true,
      canvass: true,
      quotations: true,
      orders: true,
      profile: true,
      store: true,
      feedback: true,
    },
  };

  function applyRolePreview(roleKey) {
    const normalized = (roleKey || "customer").toLowerCase();
    const matrix = ROLE_PERMISSIONS[normalized] || ROLE_PERMISSIONS.customer;

    permRows.forEach((row) => {
      const key = row.dataset.permKey;
      const checkbox = row.querySelector(".js-perm-check");
      if (checkbox && key in matrix) {
        checkbox.checked = Boolean(matrix[key]);
      }
    });
  }

  const initialRole =
    (mainRoleSelect && mainRoleSelect.value) ||
    (rbacRoleSelect && rbacRoleSelect.value) ||
    "customer";
  applyRolePreview(initialRole);

  if (mainRoleSelect && mainRoleSelect.tagName === "SELECT") {
    mainRoleSelect.addEventListener("change", () => {
      if (rbacRoleSelect) rbacRoleSelect.value = mainRoleSelect.value;
      applyRolePreview(mainRoleSelect.value);
    });
  }

  if (rbacRoleSelect) {
    rbacRoleSelect.addEventListener("change", () => {
      if (mainRoleSelect && mainRoleSelect.tagName === "SELECT") {
        mainRoleSelect.value = rbacRoleSelect.value;
      }
      applyRolePreview(rbacRoleSelect.value);
    });
  }

}

document.addEventListener("DOMContentLoaded", initializeUserEdit);
document.addEventListener("admin:content-updated", initializeUserEdit);