(() => {
  "use strict";

  const state = {
    vms: [],
    selectedVmId: null,
    consoleMode: "ssh", // "ssh" | "serial"
    selectedVcpu: 2,
    launchingCount: 0,
    // Map<"vmId:mode", { term, fitAddon, ws, paneEl, decoder }>
    terminals: new Map(),
  };

  // DOM Elements
  const sysSubtitle = document.getElementById("sys-subtitle");
  const statActiveVms = document.getElementById("stat-active-vms");
  const statHostCpus = document.getElementById("stat-host-cpus");
  const statHostRam = document.getElementById("stat-host-ram");

  const launchForm = document.getElementById("launch-form");
  const vmNameInput = document.getElementById("vm-name");
  const memRange = document.getElementById("mem-range");
  const memReadout = document.getElementById("mem-readout");
  const memPresets = document.getElementById("mem-presets");
  const diskRange = document.getElementById("disk-range");
  const diskReadout = document.getElementById("disk-readout");
  const diskPresets = document.getElementById("disk-presets");
  const vcpuPresets = document.getElementById("vcpu-presets");
  const vcpuReadout = document.getElementById("vcpu-readout");
  const playBtn = document.getElementById("play-btn");
  const playBtnLabel = document.getElementById("play-btn-label");

  const sessionsCountBadge = document.getElementById("sessions-count-badge");
  const sessionsList = document.getElementById("sessions-list");

  const consoleEmptyState = document.getElementById("console-empty-state");
  const consoleActiveView = document.getElementById("console-active-view");
  const consoleStatusDot = document.getElementById("console-status-dot");
  const consoleVmName = document.getElementById("console-vm-name");
  const consoleVmId = document.getElementById("console-vm-id");
  const consoleVmSpecs = document.getElementById("console-vm-specs");
  const tabSsh = document.getElementById("tab-ssh");
  const tabSerial = document.getElementById("tab-serial");
  const btnNewShell = document.getElementById("btn-new-shell");
  const btnClearTerm = document.getElementById("btn-clear-term");

  const sshCmdLocal = document.getElementById("ssh-cmd-local");
  const sshIpRow = document.getElementById("ssh-ip-row");
  const sshCmdIp = document.getElementById("ssh-cmd-ip");
  const sshPwVal = document.getElementById("ssh-pw-val");
  const terminalsStage = document.getElementById("terminals-stage");
  const toastContainer = document.getElementById("toast-container");

  function formatSizeMib(mib) {
    if (mib >= 1024) {
      const gib = mib / 1024;
      return Number.isInteger(gib) ? `${gib} GiB` : `${gib.toFixed(1)} GiB`;
    }
    return `${mib} MiB`;
  }

  function showToast(msg, isError = false) {
    const el = document.createElement("div");
    el.className = isError ? "toast error" : "toast";
    el.textContent = msg;
    toastContainer.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 3400);
  }

  async function copyText(text) {
    if (!text || text === "-") return;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      showToast("Copied to clipboard");
    } catch (_err) {
      showToast("Failed to copy", true);
    }
  }

  async function apiFetch(url, options = {}) {
    const opts = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const resp = await fetch(url, opts);
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try {
        const body = await resp.json();
        if (body && body.detail) detail = body.detail;
      } catch (_e) {
        // ignore parse error
      }
      throw new Error(detail);
    }
    if (resp.status === 204) return null;
    return resp.json();
  }

  // Launcher Controls
  function syncMemoryUi(val) {
    const mib = parseInt(val, 10);
    memRange.value = String(mib);
    memReadout.textContent = `${formatSizeMib(mib)} (${mib} MiB)`;
    memPresets.querySelectorAll(".preset-chip").forEach((btn) => {
      btn.classList.toggle("active", parseInt(btn.dataset.mem, 10) === mib);
    });
  }

  function syncDiskUi(val) {
    const mib = parseInt(val, 10);
    diskRange.value = String(mib);
    diskReadout.textContent = formatSizeMib(mib);
    diskPresets.querySelectorAll(".preset-chip").forEach((btn) => {
      btn.classList.toggle("active", parseInt(btn.dataset.disk, 10) === mib);
    });
  }

  function syncVcpuUi(val) {
    const count = parseInt(val, 10);
    state.selectedVcpu = count;
    vcpuReadout.textContent = count === 1 ? "1 vCPU" : `${count} vCPUs`;
    vcpuPresets.querySelectorAll(".preset-chip").forEach((btn) => {
      btn.classList.toggle("active", parseInt(btn.dataset.vcpu, 10) === count);
    });
  }

  memRange.addEventListener("input", (e) => syncMemoryUi(e.target.value));
  memPresets.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-mem]");
    if (btn) syncMemoryUi(btn.dataset.mem);
  });

  diskRange.addEventListener("input", (e) => syncDiskUi(e.target.value));
  diskPresets.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-disk]");
    if (btn) syncDiskUi(btn.dataset.disk);
  });

  vcpuPresets.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-vcpu]");
    if (btn) syncVcpuUi(btn.dataset.vcpu);
  });

  // Launch Play Handler (supports launching multiple VMs concurrently)
  launchForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      name: vmNameInput.value.trim() || null,
      mem_size_mib: parseInt(memRange.value, 10),
      disk_size_mib: parseInt(diskRange.value, 10),
      vcpu_count: state.selectedVcpu,
    };
    vmNameInput.value = "";

    state.launchingCount += 1;
    updatePlayButtonState();
    showToast(
      `Booting microVM (${formatSizeMib(payload.mem_size_mib)} RAM, ${formatSizeMib(payload.disk_size_mib)} Disk)...`
    );

    try {
      const created = await apiFetch("/api/vms", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      await refreshAll();
      selectVmSession(created.id);
      const sec = created.boot_time_ms ? (created.boot_time_ms / 1000).toFixed(2) : "1.0";
      showToast(`MicroVM '${created.name}' ready in ${sec}s (SSH port ${created.ssh_port})`);
    } catch (err) {
      showToast(`Launch failed: ${err.message}`, true);
      await refreshAll();
    } finally {
      state.launchingCount = Math.max(0, state.launchingCount - 1);
      updatePlayButtonState();
    }
  });

  function updatePlayButtonState() {
    if (state.launchingCount > 0) {
      playBtn.classList.add("launching");
      playBtnLabel.textContent =
        state.launchingCount === 1
          ? "Launching... (Click to spawn another)"
          : `Launching (${state.launchingCount})...`;
    } else {
      playBtn.classList.remove("launching");
      playBtnLabel.textContent = "Launch microVM";
    }
  }

  // Terminal / WebSocket Manager
  function termKey(vmId, mode) {
    return `${vmId}:${mode}`;
  }

  function disposeVmTerminals(vmId) {
    for (const mode of ["ssh", "serial"]) {
      const key = termKey(vmId, mode);
      const entry = state.terminals.get(key);
      if (entry) {
        try {
          if (entry.ws && entry.ws.readyState <= 1) entry.ws.close();
        } catch (_e) {}
        try {
          entry.term.dispose();
        } catch (_e) {}
        entry.paneEl.remove();
        state.terminals.delete(key);
      }
    }
  }

  function ensureTerminalSession(vm, mode, forceReconnect = false) {
    const key = termKey(vm.id, mode);
    if (forceReconnect && state.terminals.has(key)) {
      const old = state.terminals.get(key);
      try {
        if (old.ws && old.ws.readyState <= 1) old.ws.close();
      } catch (_e) {}
      try {
        old.term.dispose();
      } catch (_e) {}
      old.paneEl.remove();
      state.terminals.delete(key);
    }

    // Hide all panes first
    state.terminals.forEach((entry) => {
      entry.paneEl.classList.add("hidden");
    });

    let entry = state.terminals.get(key);
    if (entry) {
      entry.paneEl.classList.remove("hidden");
      requestAnimationFrame(() => {
        entry.fitAddon.fit();
        entry.term.focus();
      });
      return entry;
    }

    const paneEl = document.createElement("div");
    paneEl.className = "term-pane";
    terminalsStage.appendChild(paneEl);

    const TerminalCtor = window.Terminal;
    const FitAddonCtor = window.FitAddon.FitAddon || window.FitAddon;

    const term = new TerminalCtor({
      cursorBlink: true,
      fontSize: 13,
      lineHeight: 1.22,
      fontFamily: '"JetBrains Mono", "Fira Code", ui-monospace, Menlo, Consolas, monospace',
      scrollback: 5000,
      theme: {
        background: "#090c10",
        foreground: "#e6edf3",
        cursor: "#ff7a3d",
        selectionBackground: "rgba(255, 122, 61, 0.28)",
        black: "#0d1117",
        red: "#ff7b72",
        green: "#3fb950",
        yellow: "#d29922",
        blue: "#58a6ff",
        magenta: "#bc8cff",
        cyan: "#39c5cf",
        white: "#b1bac4",
        brightBlack: "#6e7681",
        brightRed: "#ffa198",
        brightGreen: "#56d364",
        brightYellow: "#e3b341",
        brightBlue: "#79c0ff",
        brightMagenta: "#d2a8ff",
        brightCyan: "#56d4dd",
        brightWhite: "#ffffff",
      },
    });

    const fitAddon = new FitAddonCtor();
    term.loadAddon(fitAddon);
    term.open(paneEl);
    fitAddon.fit();

    const wsProto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const cols = term.cols || 100;
    const rows = term.rows || 30;
    const wsUrl = `${wsProto}//${window.location.host}/ws/vms/${encodeURIComponent(
      vm.id
    )}/console?mode=${encodeURIComponent(mode)}&cols=${cols}&rows=${rows}`;

    const ws = new WebSocket(wsUrl);
    ws.binaryType = "arraybuffer";
    const decoder = new TextDecoder("utf-8");

    entry = { term, fitAddon, ws, paneEl, decoder };
    state.terminals.set(key, entry);

    ws.addEventListener("open", () => {
      fitAddon.fit();
      ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
      term.focus();
    });

    ws.addEventListener("message", (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        const text = decoder.decode(new Uint8Array(ev.data), { stream: true });
        if (text) term.write(text);
      } else if (typeof ev.data === "string") {
        if (ev.data.startsWith('{"type":"pong"}')) return;
        term.write(ev.data);
      }
    });

    ws.addEventListener("close", () => {
      term.write("\r\n\x1b[90m[Session disconnected. Click Reconnect to open a new shell.]\x1b[0m\r\n");
    });

    term.onData((data) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "input", data }));
      }
    });

    term.onResize(({ cols: newCols, rows: newRows }) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "resize", cols: newCols, rows: newRows }));
      }
    });

    requestAnimationFrame(() => {
      fitAddon.fit();
      term.focus();
    });

    return entry;
  }

  // ResizeObserver keeps active terminal fitted cleanly
  const stageObserver = new ResizeObserver(() => {
    if (!state.selectedVmId) return;
    const activeEntry = state.terminals.get(termKey(state.selectedVmId, state.consoleMode));
    if (activeEntry) {
      try {
        activeEntry.fitAddon.fit();
      } catch (_e) {}
    }
  });
  stageObserver.observe(terminalsStage);

  // Select VM Session -> Open Right-Hand WebConsole
  function selectVmSession(vmId, forceReconnect = false) {
    const vm = state.vms.find((v) => v.id === vmId);
    if (!vm) {
      state.selectedVmId = null;
      renderConsoleHeader(null);
      renderSessionsList();
      return;
    }
    state.selectedVmId = vmId;
    renderSessionsList();
    renderConsoleHeader(vm);
    ensureTerminalSession(vm, state.consoleMode, forceReconnect);
  }

  function renderConsoleHeader(vm) {
    if (!vm) {
      consoleEmptyState.classList.remove("hidden");
      consoleActiveView.classList.add("hidden");
      return;
    }

    consoleEmptyState.classList.add("hidden");
    consoleActiveView.classList.remove("hidden");

    consoleStatusDot.className = `status-dot ${vm.status}`;
    consoleVmName.textContent = vm.name;
    consoleVmId.textContent = `(${vm.id})`;
    consoleVmSpecs.textContent = `${vm.vcpu_count} vCPU • ${formatSizeMib(
      vm.mem_size_mib
    )} RAM • ${formatSizeMib(vm.disk_size_mib)} Disk`;

    sshCmdLocal.textContent = vm.ssh_command_local;
    sshCmdLocal.title = vm.ssh_command_local;

    if (vm.ssh_command_ip) {
      sshIpRow.classList.remove("hidden");
      sshCmdIp.textContent = vm.ssh_command_ip;
      sshCmdIp.title = vm.ssh_command_ip;
    } else {
      sshIpRow.classList.add("hidden");
    }
    sshPwVal.textContent = vm.ssh_password;

    tabSsh.classList.toggle("active", state.consoleMode === "ssh");
    tabSerial.classList.toggle("active", state.consoleMode === "serial");
  }

  tabSsh.addEventListener("click", () => {
    if (state.consoleMode === "ssh") return;
    state.consoleMode = "ssh";
    if (state.selectedVmId) selectVmSession(state.selectedVmId);
  });

  tabSerial.addEventListener("click", () => {
    if (state.consoleMode === "serial") return;
    state.consoleMode = "serial";
    if (state.selectedVmId) selectVmSession(state.selectedVmId);
  });

  btnNewShell.addEventListener("click", () => {
    if (state.selectedVmId) {
      selectVmSession(state.selectedVmId, true);
    }
  });

  btnClearTerm.addEventListener("click", () => {
    if (!state.selectedVmId) return;
    const entry = state.terminals.get(termKey(state.selectedVmId, state.consoleMode));
    if (entry) {
      entry.term.clear();
      entry.term.focus();
    }
  });

  document.getElementById("ssh-bar").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-copy-target]");
    if (!btn) return;
    const targetEl = document.getElementById(btn.dataset.copyTarget);
    if (targetEl) copyText(targetEl.textContent);
  });

  // VM Lifecycle Actions
  async function performVmAction(vmId, action) {
    try {
      if (action === "delete") {
        disposeVmTerminals(vmId);
        await apiFetch(`/api/vms/${encodeURIComponent(vmId)}`, { method: "DELETE" });
        if (state.selectedVmId === vmId) {
          state.selectedVmId = null;
        }
        showToast("MicroVM destroyed");
      } else if (action === "stop") {
        disposeVmTerminals(vmId);
        await apiFetch(`/api/vms/${encodeURIComponent(vmId)}/stop`, { method: "POST" });
        showToast("MicroVM stopped");
      } else if (action === "start") {
        showToast("Starting microVM...");
        await apiFetch(`/api/vms/${encodeURIComponent(vmId)}/start`, { method: "POST" });
        disposeVmTerminals(vmId);
        await refreshAll();
        selectVmSession(vmId, true);
        showToast("MicroVM started");
        return;
      } else if (action === "pause") {
        await apiFetch(`/api/vms/${encodeURIComponent(vmId)}/pause`, { method: "POST" });
        showToast("MicroVM vCPUs paused");
      } else if (action === "resume") {
        await apiFetch(`/api/vms/${encodeURIComponent(vmId)}/resume`, { method: "POST" });
        showToast("MicroVM resumed");
      }
      await refreshAll();
    } catch (err) {
      showToast(`Action failed: ${err.message}`, true);
      await refreshAll();
    }
  }

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str == null ? "" : String(str);
    return div.innerHTML;
  }

  function renderSessionsList() {
    const activeCount = state.vms.filter((v) =>
      ["running", "starting", "paused"].includes(v.status)
    ).length;
    sessionsCountBadge.textContent = `${activeCount} Active / ${state.vms.length} Total`;
    statActiveVms.textContent = String(activeCount);

    if (state.vms.length === 0) {
      sessionsList.innerHTML =
        '<div class="empty-sessions">No microVMs spawned yet. Configure Memory &amp; Disk above and press Play.</div>';
      return;
    }

    sessionsList.innerHTML = state.vms
      .map((vm) => {
        const isSelected = vm.id === state.selectedVmId;
        const bootSec = vm.boot_time_ms ? `${(vm.boot_time_ms / 1000).toFixed(2)}s` : "";
        const sshEndpoint = vm.bridge_ip
          ? `127.0.0.1:${vm.ssh_port} • ${vm.bridge_ip}`
          : `127.0.0.1:${vm.ssh_port} (${vm.status})`;

        let actionBtns = "";
        if (vm.status === "running") {
          actionBtns += `<button type="button" class="btn btn-xs" data-action="copy-ssh" data-id="${escapeHtml(vm.id)}" title="Copy SSH command">SSH</button>`;
          actionBtns += `<button type="button" class="btn btn-xs" data-action="pause" data-id="${escapeHtml(vm.id)}" title="Pause microVM">Pause</button>`;
          actionBtns += `<button type="button" class="btn btn-xs" data-action="stop" data-id="${escapeHtml(vm.id)}" title="Stop microVM">Stop</button>`;
        } else if (vm.status === "paused") {
          actionBtns += `<button type="button" class="btn btn-xs" data-action="resume" data-id="${escapeHtml(vm.id)}" title="Resume microVM">Resume</button>`;
          actionBtns += `<button type="button" class="btn btn-xs" data-action="stop" data-id="${escapeHtml(vm.id)}" title="Stop microVM">Stop</button>`;
        } else if (vm.status === "stopped" || vm.status === "error") {
          actionBtns += `<button type="button" class="btn btn-xs" data-action="start" data-id="${escapeHtml(vm.id)}" title="Boot microVM">Start</button>`;
        }
        actionBtns += `<button type="button" class="btn btn-xs btn-danger" data-action="delete" data-id="${escapeHtml(vm.id)}" title="Destroy microVM &amp; disk">Destroy</button>`;

        return `
          <div class="vm-card ${isSelected ? "selected" : ""}" data-vm-card="${escapeHtml(vm.id)}">
            <div class="vm-card-top">
              <div class="vm-title-group">
                <span class="status-dot ${escapeHtml(vm.status)}" title="Status: ${escapeHtml(vm.status)}"></span>
                <span class="vm-name">${escapeHtml(vm.name)}</span>
                <span class="vm-id-pill">${escapeHtml(vm.id)}</span>
              </div>
              ${bootSec ? `<span class="boot-badge" title="Boot time">${escapeHtml(bootSec)}</span>` : ""}
            </div>
            <div class="vm-specs-row">
              <span class="spec-tag">${formatSizeMib(vm.mem_size_mib)} RAM</span>
              <span class="spec-tag">${formatSizeMib(vm.disk_size_mib)} Disk</span>
              <span class="spec-tag">${vm.vcpu_count} vCPU</span>
            </div>
            <div class="vm-card-bottom">
              <span class="vm-ssh-mini" title="${escapeHtml(sshEndpoint)}">ssh ${escapeHtml(sshEndpoint)}</span>
              <div class="vm-actions">${actionBtns}</div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  sessionsList.addEventListener("click", (e) => {
    const actionBtn = e.target.closest("[data-action]");
    if (actionBtn) {
      e.stopPropagation();
      const action = actionBtn.dataset.action;
      const vmId = actionBtn.dataset.id;
      if (action === "copy-ssh") {
        const vm = state.vms.find((v) => v.id === vmId);
        if (vm) copyText(vm.ssh_command_local);
        return;
      }
      performVmAction(vmId, action);
      return;
    }

    const card = e.target.closest("[data-vm-card]");
    if (card) {
      selectVmSession(card.dataset.vmCard);
    }
  });

  async function refreshSystemInfo() {
    try {
      const info = await apiFetch("/api/system");
      sysSubtitle.textContent = `${info.firecracker_version} • ${info.guest_kernel} • ${info.guest_os}`;
      statHostCpus.textContent = String(info.host_cpus);
      statHostRam.textContent = formatSizeMib(info.host_mem_avail_mib);
    } catch (_e) {
      sysSubtitle.textContent = "Firecracker MicroVM Orchestrator";
    }
  }

  async function refreshVms() {
    try {
      const list = await apiFetch("/api/vms");
      state.vms = list;
      renderSessionsList();

      if (state.selectedVmId) {
        const current = state.vms.find((v) => v.id === state.selectedVmId);
        renderConsoleHeader(current || null);
        if (!current) state.selectedVmId = null;
      } else {
        const firstRunning = state.vms.find((v) => v.status === "running");
        if (firstRunning) {
          selectVmSession(firstRunning.id);
        }
      }
    } catch (_e) {
      // ignore transient poll errors
    }
  }

  async function refreshAll() {
    await Promise.all([refreshSystemInfo(), refreshVms()]);
  }

  // Initialize UI
  syncMemoryUi(512);
  syncDiskUi(2048);
  syncVcpuUi(2);
  refreshAll();
  setInterval(refreshAll, 4000);
})();
