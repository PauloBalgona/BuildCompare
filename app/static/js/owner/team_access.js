    const initializeTeamInviteDialog = () => {
      const inviteDialog = document.getElementById("ownerTeamInviteDialog");
      if (inviteDialog?.dataset.open === "true" && !inviteDialog.open) {
        inviteDialog.showModal();
      }
    };

    document.addEventListener("staff:content-updated", initializeTeamInviteDialog);
    initializeTeamInviteDialog();
