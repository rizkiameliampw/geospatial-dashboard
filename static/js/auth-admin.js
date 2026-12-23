(() => {
  "use strict";
  const SC = window.SC;
  const { state, $, formatNum, escapeHtml, openDialog, closeDialog } = SC;

  // ── AUTHENTICATION & MONTHLY UPLOAD MODAL ─────────────────────────────────
  async function checkAuthSession() {
    const res = await fetch("/api/me");
    const me = await res.json();
    state.user = me;
    updateAuthUI();
  }

  function computeUserInitials(name) {
    const words = String(name || "")
      .replace(/[^A-Za-z0-9\s]/g, " ")
      .trim()
      .split(/\s+/)
      .filter(Boolean);
    if (words.length >= 2) {
      return (words[0][0] + words[words.length - 1][0]).toUpperCase();
    }
    if (words.length === 1) {
      return words[0].slice(0, 2).toUpperCase();
    }
    return "SA";
  }

  function updateAuthUI() {
    const loggedIn = Boolean(state.user.logged_in);
    const isAdmin = loggedIn && state.user.role === "admin";
    const uname = state.user.username || "Administrator";
    const roleLabel = isAdmin ? "Administrator" : "Viewer";
    const sourceLabel =
      state.user.auth_source === "Local Admin" ? "Local Account" : "Active Directory User";

    $("btnOpenUploadDesktop").classList.toggle("hidden", !isAdmin);
    $("btnOpenGeotechReport")?.classList.toggle("hidden", !isAdmin);
    SC.renderVectorLayerList?.();
    $("btnOpenUploadMobile").classList.toggle("hidden", !isAdmin);

    // Desktop user icon button: outline icon when logged out, filled blue initials when logged in
    $("btnUserMenu")?.classList.toggle("is-authed", loggedIn);
    $("userAvatarIcon")?.classList.toggle("hidden", loggedIn);
    $("userAvatarInitials")?.classList.toggle("hidden", !loggedIn);
    $("userOnlineDot")?.classList.toggle("hidden", !loggedIn);

    // Desktop user dropdown states
    $("userDropdownGuest")?.classList.toggle("hidden", loggedIn);
    $("userDropdownAuthed")?.classList.toggle("hidden", !loggedIn);
    $("userDropdownLogoutWrap")?.classList.toggle("hidden", !loggedIn);

    // Mobile drawer states
    $("userChipMobile")?.classList.toggle("hidden", !loggedIn);
    $("btnOpenLoginMobile")?.classList.toggle("hidden", loggedIn);

    if (loggedIn) {
      const initials = computeUserInitials(uname);
      if ($("userAvatarInitials")) $("userAvatarInitials").textContent = initials;
      if ($("udAvatarInitials")) $("udAvatarInitials").textContent = initials;
      if ($("userNameDesktop")) $("userNameDesktop").textContent = uname;
      if ($("userAuthSource")) $("userAuthSource").textContent = sourceLabel;
      if ($("userRoleBadge")) $("userRoleBadge").textContent = `Hak Akses : ${roleLabel}`;
      if ($("userNameMobile")) $("userNameMobile").textContent = uname;
      if ($("userRoleMobile")) $("userRoleMobile").textContent = `${sourceLabel} • Hak Akses : ${roleLabel}`;
    }
  }

  async function refreshBatchesTable() {
    const tbody = $("batchTableBody");
    try {
      const res = await fetch("/api/batches");
      const data = await res.json();
      const batches = data.batches || [];
      if (!batches.length) {
        tbody.innerHTML = `<tr><td colspan="7" class="text-muted">Belum ada riwayat upload.</td></tr>`;
        return;
      }
      const isAdmin = state.user.logged_in && state.user.role === "admin";
      tbody.innerHTML = batches
        .map(
          (b) => `
          <tr>
            <td>#${b.id}</td>
            <td><span class="batch-tag ${b.batch_type === "assay" ? "assay" : "survey"}">${b.batch_type === "assay" ? "Kadar" : b.batch_type === "geotech" ? "Geotech" : "Survey"}</span></td>
            <td><strong>${escapeHtml(b.filename)}</strong></td>
            <td>${escapeHtml(b.uploaded_by)}</td>
            <td>${escapeHtml(b.uploaded_at || "-")}</td>
            <td>${
              b.batch_type === "assay"
                ? `${formatNum(b.updated_rows)} update`
                : b.batch_type === "geotech"
                ? `${formatNum(b.inserted_rows)} masuk${b.updated_rows ? ` / ${formatNum(b.updated_rows)} upd` : ""}`
                : `${formatNum(b.active_points)} aktif${b.updated_rows ? ` / ${formatNum(b.updated_rows)} upd` : ""}`
            }</td>
            <td>
              ${
                isAdmin
                  ? `<button type="button" class="btn-danger-xs" data-del-batch="${b.id}" data-btype="${escapeHtml(b.batch_type || "survey")}">Hapus</button>`
                  : `-`
              }
            </td>
          </tr>
        `
        )
        .join("");

      tbody.querySelectorAll("[data-del-batch]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const bid = btn.dataset.delBatch;
          const btype = btn.dataset.btype;
          const msg =
            btype === "assay"
              ? `Hapus catatan riwayat update kadar #${bid}? (Titik koordinat survei tidak ikut terhapus)`
              : btype === "geotech"
              ? `Hapus batch monitoring geotech #${bid} beserta data pengukuran hariannya?`
              : `Hapus batch #${bid} beserta seluruh titik koordinatnya?`;
          if (!confirm(msg)) return;
          const delRes = await fetch(`/api/batches/${bid}`, { method: "DELETE" });
          if (delRes.ok) {
            await SC.fetchFilterMetadata();
            await SC.fetchAndRenderPoints(false);
            await SC.fetchAndRenderGeotechStakes();
            await refreshBatchesTable();
          }
        });
      });
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="7" class="text-muted">Gagal memuat riwayat batch.</td></tr>`;
    }
  }

  function setupModalsAndUpload() {
    const closeUserMenu = () => {
      $("userDropdown")?.classList.add("hidden");
      $("btnUserMenu")?.setAttribute("aria-expanded", "false");
    };

    $("btnUserMenu")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const dd = $("userDropdown");
      if (!dd) return;
      const willOpen = dd.classList.contains("hidden");
      dd.classList.toggle("hidden", !willOpen);
      $("btnUserMenu").setAttribute("aria-expanded", willOpen ? "true" : "false");
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest("#userMenuWrap")) closeUserMenu();
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeUserMenu();
    });

    const openLogin = () => {
      closeUserMenu();
      $("loginError").classList.add("hidden");
      openDialog("loginModal");
      $("loginUsername").focus();
    };
    const openUpload = () => {
      $("uploadResultBox").classList.add("hidden");
      $("assayResultBox").classList.add("hidden");
      $("locMergeResult").classList.add("hidden");
      $("geotechResultBox")?.classList.add("hidden");
      openDialog("uploadModal");
      refreshBatchesTable();
      refreshAdminLocations();
    };

    // Modal Tab Switcher (Survey / Assay K-N / Rapihkan Lokasi)
    document.querySelectorAll("#uploadModal .tab-btn").forEach((tabBtn) => {
      tabBtn.addEventListener("click", () => {
        const targetId = tabBtn.dataset.tab;
        document.querySelectorAll("#uploadModal .tab-btn").forEach((b) => {
          const active = b === tabBtn;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        document.querySelectorAll("#uploadModal .tab-pane").forEach((pane) => {
          pane.classList.toggle("hidden", pane.id !== targetId);
          pane.classList.toggle("active", pane.id === targetId);
        });
        if (targetId === "tabLokasi") refreshAdminLocations();
        if (targetId === "tabSurvey") refreshBatchesTable();
        if (targetId === "tabSettings") loadAdminSiteSettings();
      });
    });

    $("btnOpenLoginDesktop").addEventListener("click", openLogin);
    $("btnOpenLoginMobile").addEventListener("click", openLogin);
    $("btnOpenUploadDesktop").addEventListener("click", openUpload);
    $("btnOpenUploadMobile").addEventListener("click", openUpload);
    $("btnRefreshBatches").addEventListener("click", refreshBatchesTable);
    setupAdminSiteSettingsControls();

    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => closeDialog(btn.dataset.close));
    });

    $("loginForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errBox = $("loginError");
      errBox.classList.add("hidden");
      $("btnSubmitLogin").disabled = true;
      try {
        const res = await fetch("/api/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            username: $("loginUsername").value.trim(),
            password: $("loginPassword").value,
          }),
        });
        const data = await res.json();
        if (!res.ok) {
          errBox.textContent = data.error || "Login gagal.";
          errBox.classList.remove("hidden");
          return;
        }
        $("loginPassword").value = "";
        closeDialog("loginModal");
        await checkAuthSession();
      } finally {
        $("btnSubmitLogin").disabled = false;
      }
    });

    const doLogout = async () => {
      closeUserMenu();
      await fetch("/api/logout", { method: "POST" });
      await checkAuthSession();
    };
    $("btnLogoutDesktop").addEventListener("click", doLogout);
    $("btnLogoutMobile").addEventListener("click", doLogout);

    // Drag & Drop File Upload
    const dz = $("uploadDropzone");
    const fileInput = $("uploadFileInput");
    const selectFile = (file) => {
      if (!file) return;
      state.selectedUploadFile = file;
      const badge = $("selectedFileBadge");
      badge.textContent = `${file.name} (${(file.size / 1024).toFixed(1)} KB)`;
      badge.classList.remove("hidden");
      $("btnStartUpload").disabled = false;
    };

    dz.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", () => selectFile(fileInput.files[0]));
    dz.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      if (e.dataTransfer.files.length) selectFile(e.dataTransfer.files[0]);
    });

    $("btnStartUpload").addEventListener("click", async () => {
      if (!state.selectedUploadFile) return;
      const btn = $("btnStartUpload");
      const resBox = $("uploadResultBox");
      btn.disabled = true;
      btn.textContent = "Memproses & Menyimpan...";
      resBox.classList.add("hidden");

      try {
        const fd = new FormData();
        fd.append("file", state.selectedUploadFile);
        const res = await fetch("/api/upload", { method: "POST", body: fd });
        const data = await res.json();
        if (!res.ok) {
          resBox.className = "upload-result is-error";
          resBox.textContent = data.error || "Gagal mengunggah file.";
          return;
        }
        const rep = data.report;
        resBox.className = "upload-result is-ok";
        const warnHtml =
          rep.warnings && rep.warnings.length
            ? `<div style="margin-top:6px;font-size:11.5px;opacity:0.85;">Catatan sanitasi (${rep.warning_count}): ${escapeHtml(rep.warnings[0])}</div>`
            : "";
        resBox.innerHTML =
          `<strong>Upload Berhasil!</strong> Batch #${rep.batch_id} (${escapeHtml(rep.filename)}): ` +
          `<strong>${formatNum(rep.inserted_rows)}</strong> titik baru masuk` +
          (rep.updated_rows ? `, <strong>${formatNum(rep.updated_rows)}</strong> kadar diperbarui` : "") +
          `, <strong>${formatNum(rep.skipped_duplicates)}</strong> duplikat dilewati.` +
          warnHtml;

        state.selectedUploadFile = null;
        fileInput.value = "";
        $("selectedFileBadge").classList.add("hidden");

        await SC.fetchFilterMetadata();
        await SC.fetchAndRenderPoints(true);
        await refreshBatchesTable();
      } finally {
        btn.textContent = "Proses & Simpan Titik Survey";
        btn.disabled = !state.selectedUploadFile;
      }
    });

    // Tab 2: Assay / Kadar Lab (K-N) Upload
    const adz = $("assayDropzone");
    const assayInput = $("assayFileInput");
    const selectAssayFile = (file) => {
      if (!file) return;
      state.selectedAssayFile = file;
      const badge = $("selectedAssayBadge");
      badge.textContent = `${file.name} (${(file.size / 1024).toFixed(1)} KB)`;
      badge.classList.remove("hidden");
      $("btnStartAssayUpload").disabled = false;
    };

    adz.addEventListener("click", () => assayInput.click());
    assayInput.addEventListener("change", () => selectAssayFile(assayInput.files[0]));
    adz.addEventListener("dragover", (e) => {
      e.preventDefault();
      adz.classList.add("dragover");
    });
    adz.addEventListener("dragleave", () => adz.classList.remove("dragover"));
    adz.addEventListener("drop", (e) => {
      e.preventDefault();
      adz.classList.remove("dragover");
      if (e.dataTransfer.files.length) selectAssayFile(e.dataTransfer.files[0]);
    });

    $("btnStartAssayUpload").addEventListener("click", async () => {
      if (!state.selectedAssayFile) return;
      const btn = $("btnStartAssayUpload");
      const resBox = $("assayResultBox");
      btn.disabled = true;
      btn.textContent = "Memproses Update Kadar...";
      resBox.classList.add("hidden");

      try {
        const fd = new FormData();
        fd.append("file", state.selectedAssayFile);
        const res = await fetch("/api/upload/assay", { method: "POST", body: fd });
        const data = await res.json();
        if (!res.ok) {
          resBox.className = "upload-result is-error";
          resBox.textContent = data.error || "Gagal memperbarui kadar.";
          return;
        }
        const rep = data.report;
        resBox.className = "upload-result is-ok";
        const unmatchedHtml =
          rep.unmatched_ids_count > 0
            ? `<div style="margin-top:6px;font-size:11.5px;opacity:0.9;"><strong>${formatNum(rep.unmatched_ids_count)} ID</strong> belum ditemukan titik koordinatnya di peta (sampel: <code>${escapeHtml((rep.unmatched_ids_sample || []).slice(0, 8).join(", "))}</code>).</div>`
            : "";
        resBox.innerHTML =
          `<strong>Update Kadar Berhasil!</strong> Batch #${rep.batch_id} (${escapeHtml(rep.filename)}): ` +
          `<strong>${formatNum(rep.updated_points)}</strong> titik diperbarui (${formatNum(rep.matched_ids)} ID cocok), ` +
          `<strong>${formatNum(rep.skipped_empty_rows)}</strong> baris K–N kosong dilewati aman.` +
          unmatchedHtml;

        state.selectedAssayFile = null;
        assayInput.value = "";
        $("selectedAssayBadge").classList.add("hidden");

        await SC.fetchFilterMetadata();
        await SC.fetchAndRenderPoints(false);
        await refreshBatchesTable();
      } finally {
        btn.textContent = "Update Kadar Berdasarkan ID";
        btn.disabled = !state.selectedAssayFile;
      }
    });

    // Tab 3: Admin Location Rename / Merge & Custom Aliases
    $("adminLocSearch").addEventListener("input", renderAdminLocationsList);
    $("btnRefreshAdminLoc").addEventListener("click", refreshAdminLocations);
    $("btnMergeLocations").addEventListener("click", async () => {
      const sources = Array.from(state.selectedAdminLocs);
      const target = $("adminLocTarget").value.trim().toUpperCase();
      const saveAlias = $("chkSaveAlias").checked;
      const resBox = $("locMergeResult");
      resBox.classList.add("hidden");

      if (!sources.length) {
        resBox.className = "upload-result is-error";
        resBox.textContent = "Centang minimal satu lokasi asal di sebelah kiri.";
        return;
      }
      if (!target) {
        resBox.className = "upload-result is-error";
        resBox.textContent = "Isi nama lokasi standar tujuan terlebih dahulu.";
        return;
      }

      const btn = $("btnMergeLocations");
      btn.disabled = true;
      btn.textContent = "Menyimpan...";
      try {
        const res = await fetch("/api/admin/locations/merge", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sources, target, save_alias: saveAlias }),
        });
        const data = await res.json();
        if (!res.ok) {
          resBox.className = "upload-result is-error";
          resBox.textContent = data.error || "Gagal menggabungkan lokasi.";
          return;
        }
        resBox.className = "upload-result is-ok";
        resBox.innerHTML =
          `Berhasil mengubah <strong>${formatNum(data.updated_points)} titik</strong> dari ` +
          `<code>${escapeHtml(data.sources.join(", "))}</code> &rarr; <strong>${escapeHtml(data.target)}</strong>.`;
        state.selectedAdminLocs.clear();
        $("adminLocTarget").value = "";
        await SC.fetchFilterMetadata();
        await SC.fetchAndRenderPoints(false);
        await refreshAdminLocations();
      } finally {
        btn.disabled = false;
        btn.textContent = "Gabungkan / Ubah Nama Lokasi";
      }
    });

    // Tab 4: Geotech Slope Monitoring Upload (.xlsx)
    const gdz = $("geotechDropzone");
    const geoInput = $("geotechFileInput");
    const selectGeotechFile = (file) => {
      if (!file) return;
      state.selectedGeotechFile = file;
      const badge = $("selectedGeotechBadge");
      badge.textContent = `${file.name} (${(file.size / 1024).toFixed(1)} KB)`;
      badge.classList.remove("hidden");
      $("btnStartGeotechUpload").disabled = false;
    };

    if (gdz && geoInput) {
      gdz.addEventListener("click", () => geoInput.click());
      geoInput.addEventListener("change", () => selectGeotechFile(geoInput.files[0]));
      gdz.addEventListener("dragover", (e) => {
        e.preventDefault();
        gdz.classList.add("dragover");
      });
      gdz.addEventListener("dragleave", () => gdz.classList.remove("dragover"));
      gdz.addEventListener("drop", (e) => {
        e.preventDefault();
        gdz.classList.remove("dragover");
        if (e.dataTransfer.files.length) selectGeotechFile(e.dataTransfer.files[0]);
      });

      $("btnStartGeotechUpload").addEventListener("click", async () => {
        if (!state.selectedGeotechFile) return;
        const btn = $("btnStartGeotechUpload");
        const resBox = $("geotechResultBox");
        btn.disabled = true;
        btn.textContent = "Memproses Data Geotech...";
        resBox.classList.add("hidden");

        try {
          const fd = new FormData();
          fd.append("file", state.selectedGeotechFile);
          const res = await fetch("/api/upload/geotech", { method: "POST", body: fd });
          const data = await res.json();
          if (!res.ok) {
            resBox.className = "upload-result is-error";
            resBox.textContent = data.error || "Gagal memproses file geotech.";
            return;
          }
          const rep = data.report;
          resBox.className = "upload-result is-ok";
          resBox.innerHTML =
            `<strong>Upload Geotech Berhasil!</strong> Batch #${rep.batch_id} (${escapeHtml(rep.filename)}): ` +
            `<strong>${formatNum(rep.stakes_count)}</strong> patok (${escapeHtml((rep.areas || []).join(", "))}), ` +
            `<strong>${formatNum(rep.inserted_rows)}</strong> pengukuran baru` +
            (rep.updated_rows ? `, <strong>${formatNum(rep.updated_rows)}</strong> diperbarui` : "") +
            `.`;

          state.selectedGeotechFile = null;
          geoInput.value = "";
          $("selectedGeotechBadge").classList.add("hidden");

          await SC.fetchAndRenderGeotechStakes();
          await refreshBatchesTable();
        } finally {
          btn.textContent = "Proses & Simpan Data Geotech";
          btn.disabled = !state.selectedGeotechFile;
        }
      });
    }
  }

  async function refreshAdminLocations() {
    if (!(state.user.logged_in && state.user.role === "admin")) return;
    try {
      const res = await fetch("/api/admin/locations");
      if (!res.ok) return;
      const data = await res.json();
      state.adminLocations = data.locations || [];
      state.adminAliases = data.aliases || [];
      renderAdminLocationsList();
      renderAdminAliasesList();
    } catch (err) {
      console.error("Failed loading admin locations:", err);
    }
  }

  function renderAdminLocationsList() {
    const box = $("adminLocChecklist");
    if (!box) return;
    const q = ($("adminLocSearch")?.value || "").trim().toUpperCase();
    box.innerHTML = "";
    state.adminLocations
      .filter((item) => !q || item.value.includes(q))
      .forEach((item) => {
        const lbl = document.createElement("label");
        lbl.className = "check-row";
        const checked = state.selectedAdminLocs.has(item.value) ? "checked" : "";
        lbl.innerHTML = `
          <span class="check-left">
            <input type="checkbox" value="${escapeHtml(item.value)}" ${checked} />
            <span>${escapeHtml(item.value)}</span>
          </span>
          <span class="check-count">${formatNum(item.count)}</span>
        `;
        const cb = lbl.querySelector("input");
        cb.addEventListener("change", () => {
          if (cb.checked) state.selectedAdminLocs.add(item.value);
          else state.selectedAdminLocs.delete(item.value);
        });
        box.appendChild(lbl);
      });
  }

  function renderAdminAliasesList() {
    const box = $("aliasListBox");
    if (!box) return;
    if (!state.adminAliases.length) {
      box.innerHTML = `<div class="text-muted">Belum ada aturan alias kustom.</div>`;
      return;
    }
    box.innerHTML = state.adminAliases
      .map(
        (a) => `
        <span class="alias-pill">
          <span>${escapeHtml(a.alias)} &rarr; <strong>${escapeHtml(a.canonical)}</strong></span>
          <button type="button" data-del-alias="${escapeHtml(a.alias)}" title="Hapus aturan alias">&times;</button>
        </span>
      `
      )
      .join("");
    box.querySelectorAll("[data-del-alias]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const alias = btn.dataset.delAlias;
        const res = await fetch(`/api/admin/locations/aliases/${encodeURIComponent(alias)}`, { method: "DELETE" });
        if (res.ok) await refreshAdminLocations();
      });
    });
  }

  // ── TAB 6: ADMIN SITE SETTINGS (BRANDING, COMMODITY, UTM, MODULES, TARP) ─
  let pendingLogoDataUrl = "";

  async function loadAdminSiteSettings() {
    const resBox = $("siteSettingsResult");
    resBox?.classList.add("hidden");
    try {
      const res = await fetch("/api/admin/settings");
      if (!res.ok) return;
      const data = await res.json();
      const cfg = data.config || {};

      if ($("setAppTitle")) $("setAppTitle").value = cfg.app_title || "";
      if ($("setCompanyName")) $("setCompanyName").value = cfg.company_name || "";
      if ($("setDeptName")) $("setDeptName").value = cfg.dept_name || "";

      pendingLogoDataUrl = cfg.logo_data_url || "";
      if ($("setLogoPreview")) {
        $("setLogoPreview").src = pendingLogoDataUrl || "/static/favicon.svg";
      }

      const profSel = $("setCommodityProfile");
      if (profSel && Array.isArray(data.presets) && data.presets.length) {
        profSel.replaceChildren();
        data.presets.forEach((p) => {
          const o = document.createElement("option");
          o.value = p.key;
          const fldTxt = p.fields?.length ? ` (${p.fields.join(", ")})` : " (Tanpa Kadar Lab)";
          o.textContent = `${p.label}${fldTxt}`;
          profSel.appendChild(o);
        });
        profSel.value = cfg.commodity?.key || "nickel";
      }

      if ($("setLocationRules")) {
        $("setLocationRules").value = cfg.location_rules_profile || "none";
      }

      const activeMods = new Set(cfg.modules || ["points", "geotech", "ortho", "dem", "vector"]);
      document.querySelectorAll(".set-mod-chk").forEach((chk) => {
        chk.checked = activeMods.has(chk.value);
      });

      const utmSel = $("setUtmPreset");
      if (utmSel && Array.isArray(data.utm_zones)) {
        utmSel.replaceChildren();
        const customOpt = document.createElement("option");
        customOpt.value = "";
        customOpt.textContent = "-- Pilih Zona UTM atau Isi Manual --";
        utmSel.appendChild(customOpt);
        data.utm_zones.forEach((z) => {
          const o = document.createElement("option");
          o.value = String(z.epsg);
          o.textContent = `${z.label} (EPSG:${z.epsg})`;
          utmSel.appendChild(o);
        });
        const curEpsg = String(cfg.utm_epsg || 32751);
        utmSel.value = Array.from(utmSel.options).some((o) => o.value === curEpsg) ? curEpsg : "";
      }
      if ($("setUtmEpsg")) $("setUtmEpsg").value = String(cfg.utm_epsg || 32751);

      if (Array.isArray(cfg.map_center) && cfg.map_center.length === 2) {
        if ($("setMapLon")) $("setMapLon").value = String(cfg.map_center[0]);
        if ($("setMapLat")) $("setMapLat").value = String(cfg.map_center[1]);
      }
      if ($("setMapZoom")) $("setMapZoom").value = String(cfg.map_zoom ?? 5.2);

      const geo = cfg.geotech || {};
      const tarp = Array.isArray(geo.tarp_thresholds) && geo.tarp_thresholds.length === 3 ? geo.tarp_thresholds : [1, 5, 10];
      if ($("setGeoSafety")) $("setGeoSafety").value = String(geo.safety_radius_cm ?? 10);
      if ($("setTarp1")) $("setTarp1").value = String(tarp[0]);
      if ($("setTarp2")) $("setTarp2").value = String(tarp[1]);
      if ($("setTarp3")) $("setTarp3").value = String(tarp[2]);
    } catch (err) {
      console.error("Failed loading site settings:", err);
    }
  }

  function setupAdminSiteSettingsControls() {
    $("setUtmPreset")?.addEventListener("change", (e) => {
      if (e.target.value && $("setUtmEpsg")) {
        $("setUtmEpsg").value = e.target.value;
      }
    });

    $("setLogoFile")?.addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      if (file.size > 200 * 1024) {
        alert("Ukuran file logo maksimal 200 KB.");
        e.target.value = "";
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        if (typeof reader.result === "string" && reader.result.startsWith("data:image/")) {
          pendingLogoDataUrl = reader.result;
          if ($("setLogoPreview")) $("setLogoPreview").src = pendingLogoDataUrl;
        }
      };
      reader.readAsDataURL(file);
    });

    $("btnClearLogo")?.addEventListener("click", () => {
      pendingLogoDataUrl = "";
      if ($("setLogoFile")) $("setLogoFile").value = "";
      if ($("setLogoPreview")) $("setLogoPreview").src = "/static/favicon.svg";
    });

    $("btnSaveSiteSettings")?.addEventListener("click", async () => {
      const btn = $("btnSaveSiteSettings");
      const resBox = $("siteSettingsResult");
      const mods = Array.from(document.querySelectorAll(".set-mod-chk"))
        .filter((c) => c.checked)
        .map((c) => c.value);

      const payload = {
        app_title: $("setAppTitle")?.value.trim() || "",
        company_name: $("setCompanyName")?.value.trim() || "",
        dept_name: $("setDeptName")?.value.trim() || "",
        commodity_profile: $("setCommodityProfile")?.value || "nickel",
        location_rules_profile: $("setLocationRules")?.value || "none",
        modules: mods,
        utm_epsg: Number($("setUtmEpsg")?.value || 32751),
        map_center_lon: Number($("setMapLon")?.value || 117.5),
        map_center_lat: Number($("setMapLat")?.value || -2.0),
        map_zoom: Number($("setMapZoom")?.value || 5.2),
        geotech_safety_radius_cm: Number($("setGeoSafety")?.value || 10),
        geotech_tarp_thresholds: [
          Number($("setTarp1")?.value || 1),
          Number($("setTarp2")?.value || 5),
          Number($("setTarp3")?.value || 10),
        ],
        logo_data_url: pendingLogoDataUrl,
      };

      btn.disabled = true;
      btn.textContent = "Menyimpan...";
      resBox?.classList.add("hidden");
      try {
        const res = await fetch("/api/admin/settings", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) {
          resBox.className = "upload-result error";
          resBox.textContent = data.error || "Gagal menyimpan pengaturan site.";
          resBox.classList.remove("hidden");
          return;
        }
        resBox.className = "upload-result success";
        resBox.innerHTML = "<strong>Pengaturan tersimpan!</strong> Memuat ulang dashboard dengan konfigurasi baru...";
        resBox.classList.remove("hidden");
        setTimeout(() => window.location.reload(), 650);
      } catch (err) {
        resBox.className = "upload-result error";
        resBox.textContent = `Gagal terhubung ke server: ${err.message}`;
        resBox.classList.remove("hidden");
      } finally {
        btn.disabled = false;
        btn.textContent = "Simpan & Terapkan Pengaturan";
      }
    });

    $("btnResetSiteSettings")?.addEventListener("click", async () => {
      if (!confirm("Kembalikan seluruh pengaturan site ke default .env?")) return;
      const btn = $("btnResetSiteSettings");
      const resBox = $("siteSettingsResult");
      btn.disabled = true;
      try {
        const res = await fetch("/api/admin/settings", { method: "DELETE" });
        const data = await res.json();
        if (!res.ok) {
          resBox.className = "upload-result error";
          resBox.textContent = data.error || "Gagal mereset pengaturan.";
          resBox.classList.remove("hidden");
          return;
        }
        resBox.className = "upload-result success";
        resBox.innerHTML = "<strong>Reset berhasil!</strong> Memuat ulang dashboard ke default .env...";
        resBox.classList.remove("hidden");
        setTimeout(() => window.location.reload(), 650);
      } finally {
        btn.disabled = false;
      }
    });
  }

  Object.assign(SC, {
    checkAuthSession,
    setupModalsAndUpload,
    refreshBatchesTable,
    refreshAdminLocations,
    loadAdminSiteSettings,
  });
})();
