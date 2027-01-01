(() => {
  "use strict";

  const STAGE_INFO = {
    input: {
      title: "1. Input Items",
      body:
        "map_items() materialises the iterable once and pre-allocates outcomes[0..n-1]. " +
        "Every item keeps its original index forever, regardless of which worker finishes first.",
    },
    pool: {
      title: "2. Worker Pool",
      body:
        "ThreadPoolExecutor(max_workers=min(concurrency, len(items))) bounds active tasks. " +
        "A shared threading.Event (stop) lets fail_fast or max_failures halt unstarted work.",
    },
    attempt: {
      title: "3. Timeout & Retry Loop",
      body:
        "_call_with_timeout() bounds waiting for Python callables (subprocess enforces timeout in run_commands). " +
        "Failures matching retry_on trigger up to retries extra attempts waiting attempt * backoff seconds via stop.wait().",
    },
    events: {
      title: "4. Thread-safe Event Stream",
      body:
        "Every start, retry, fail, and finish emits an Event under a dedicated lock so " +
        "callbacks and --events JSONL files never interleave lines across worker threads.",
    },
    report: {
      title: "5. Ordered Report",
      body:
        "outcomes[index] holds ok, value, error, attempts, and duration_ms. " +
        "report.to_dict() emits JSON; report.raise_if_failed() raises AggregateError with every failure attached.",
    },
  };

  const state = {
    presets: [],
    activePreset: "flaky_api",
    snippetTab: "python",
    eventFilter: "all",
    abortController: null,
    items: [],
    spans: [],
    events: [],
    report: null,
    maxElapsedMs: 100,
    peakInFlight: 0,
  };

  const $ = (id) => document.getElementById(id);

  function setStage(stageId) {
    const info = STAGE_INFO[stageId] || STAGE_INFO.input;
    document.querySelectorAll(".stage").forEach((el) => {
      el.classList.toggle("active", el.dataset.stage === stageId);
    });
    const detail = $("stage-detail");
    detail.textContent = "";
    const strong = document.createElement("strong");
    strong.textContent = info.title + " — ";
    detail.appendChild(strong);
    detail.appendChild(document.createTextNode(info.body));
  }

  function initTheme() {
    const toggle = $("theme-toggle");
    const saved = localStorage.getItem("trawl-theme");
    const initial = saved === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = initial;
    toggle.textContent = initial === "dark" ? "Light mode" : "Dark mode";
    toggle.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      localStorage.setItem("trawl-theme", next);
      toggle.textContent = next === "dark" ? "Light mode" : "Dark mode";
    });
  }

  function getItemsFromTextarea() {
    return $("ctrl-items")
      .value.split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
  }

  function getConfig() {
    const timeoutRaw = Number($("ctrl-timeout").value);
    const maxFailRaw = $("ctrl-max-failures").value.trim();
    return {
      preset: state.activePreset,
      concurrency: Number($("ctrl-concurrency").value),
      timeout: timeoutRaw > 0 ? Number(timeoutRaw.toFixed(2)) : null,
      retries: Number($("ctrl-retries").value),
      backoff: Number(Number($("ctrl-backoff").value).toFixed(2)),
      fail_fast: $("ctrl-fail-fast").checked,
      max_failures: maxFailRaw ? Number(maxFailRaw) : null,
      include_values: $("ctrl-include-values").checked,
      items: getItemsFromTextarea(),
    };
  }

  function syncOutputs() {
    const cfg = getConfig();
    $("val-concurrency").textContent = String(cfg.concurrency);
    $("val-timeout").textContent = cfg.timeout === null ? "off" : `${cfg.timeout.toFixed(2)}s`;
    $("val-retries").textContent = String(cfg.retries);
    $("val-backoff").textContent = `${cfg.backoff.toFixed(2)}s`;
    $("item-count").textContent = `${cfg.items.length} item${cfg.items.length === 1 ? "" : "s"}`;
    renderSnippet(cfg);
  }

  function renderSnippet(cfg) {
    let text = "";
    if (state.snippetTab === "python") {
      const lines = [
        "from trawl import map_items",
        "",
        "report = map_items(",
        "    work,",
        `    items,  # ${cfg.items.length} item(s)`,
        `    concurrency=${cfg.concurrency},`,
      ];
      if (cfg.timeout !== null) lines.push(`    timeout=${cfg.timeout},`);
      if (cfg.retries > 0) lines.push(`    retries=${cfg.retries},`);
      if (cfg.backoff > 0) lines.push(`    backoff=${cfg.backoff},`);
      if (cfg.fail_fast) lines.push("    fail_fast=True,");
      if (cfg.max_failures !== null) lines.push(`    max_failures=${cfg.max_failures},`);
      lines.push(")");
      lines.push("");
      lines.push("print(report.total, len(report.failures), report.duration_ms)");
      lines.push("report.raise_if_failed()");
      text = lines.join("\n");
    } else if (state.snippetTab === "xargs") {
      const flags = [`--input items.txt`, `--concurrency ${cfg.concurrency}`];
      if (cfg.timeout !== null) flags.push(`--timeout ${cfg.timeout}`);
      if (cfg.retries > 0) flags.push(`--retries ${cfg.retries}`);
      if (cfg.backoff > 0) flags.push(`--backoff ${cfg.backoff}`);
      if (cfg.fail_fast) flags.push("--fail-fast");
      if (cfg.max_failures !== null) flags.push(`--max-failures ${cfg.max_failures}`);
      flags.push("--report report.json");
      flags.push("--events events.jsonl");
      text = `trawl xargs \\\n  ${flags.join(" \\\n  ")} \\\n  -- curl -sfS {}`;
    } else {
      const flags = ["--function mymodule.work", "--input items.json", `--concurrency ${cfg.concurrency}`];
      if (cfg.timeout !== null) flags.push(`--timeout ${cfg.timeout}`);
      if (cfg.retries > 0) flags.push(`--retries ${cfg.retries}`);
      if (cfg.backoff > 0) flags.push(`--backoff ${cfg.backoff}`);
      if (cfg.fail_fast) flags.push("--fail-fast");
      if (cfg.max_failures !== null) flags.push(`--max-failures ${cfg.max_failures}`);
      flags.push("--json");
      text = `trawl fan \\\n  ${flags.join(" \\\n  ")}`;
    }
    $("live-snippet").querySelector("code").textContent = text;
  }

  function renderPresets() {
    const row = $("preset-row");
    row.textContent = "";
    state.presets.forEach((preset) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card" + (preset.id === state.activePreset ? " active" : "");
      btn.setAttribute("role", "radio");
      btn.setAttribute("aria-checked", String(preset.id === state.activePreset));

      const title = document.createElement("div");
      title.className = "preset-title";
      title.textContent = preset.title;

      const tag = document.createElement("div");
      tag.className = "preset-tagline";
      tag.textContent = preset.tagline;

      btn.appendChild(title);
      btn.appendChild(tag);
      btn.addEventListener("click", () => selectPreset(preset.id));
      row.appendChild(btn);
    });
  }

  function selectPreset(presetId) {
    const preset = state.presets.find((p) => p.id === presetId);
    if (!preset) return;
    state.activePreset = preset.id;
    $("preset-desc").textContent = preset.description;
    $("ctrl-concurrency").value = String(preset.defaults.concurrency);
    $("ctrl-timeout").value = String(preset.defaults.timeout ?? 0);
    $("ctrl-retries").value = String(preset.defaults.retries);
    $("ctrl-backoff").value = String(preset.defaults.backoff);
    $("ctrl-fail-fast").checked = Boolean(preset.defaults.fail_fast);
    $("ctrl-max-failures").value = preset.defaults.max_failures ? String(preset.defaults.max_failures) : "";
    $("ctrl-items").value = preset.items.join("\n");
    renderPresets();
    syncOutputs();
  }

  function renderTimeline() {
    const container = $("timeline");
    if (!state.items.length) {
      container.className = "timeline-empty";
      container.textContent = "Run a batch to view the concurrency timeline.";
      return;
    }

    container.className = "timeline-wrap";
    container.textContent = "";
    const scale = Math.max(state.maxElapsedMs, 100);

    state.items.forEach((item, idx) => {
      const lane = document.createElement("div");
      lane.className = "lane";

      const label = document.createElement("div");
      label.className = "lane-label";
      label.title = item;
      const idxSpan = document.createElement("span");
      idxSpan.className = "lane-idx";
      idxSpan.textContent = `[${idx}]`;
      label.appendChild(idxSpan);
      label.appendChild(document.createTextNode(item));

      const track = document.createElement("div");
      track.className = "lane-track";

      const spans = state.spans.filter((s) => s.index === idx);
      let laneEnd = 0;
      spans.forEach((span) => {
        const bar = document.createElement("div");
        bar.className = `bar bar-${span.status}`;
        const start = span.start_ms;
        const end = span.end_ms ?? state.maxElapsedMs;
        laneEnd = Math.max(laneEnd, end);
        const leftPct = Math.min(99, (start / scale) * 100);
        const widthPct = span.status === "skipped" ? 2.5 : Math.max(1.4, ((end - start) / scale) * 100);
        bar.style.left = `${leftPct}%`;
        bar.style.width = `${Math.min(100 - leftPct, widthPct)}%`;
        bar.title = `attempt ${span.attempt}: ${span.status} (${start.toFixed(0)}–${end.toFixed(0)} ms)` +
          (span.error ? ` — ${span.error}` : "");
        track.appendChild(bar);
      });

      const ms = document.createElement("div");
      ms.className = "lane-ms";
      const outcome = state.report?.outcomes?.[idx];
      if (outcome) {
        ms.textContent = `${Math.round(outcome.duration_ms)}ms`;
      } else if (spans.length) {
        ms.textContent = `${Math.round(laneEnd)}ms`;
      } else {
        ms.textContent = "—";
      }

      lane.appendChild(label);
      lane.appendChild(track);
      lane.appendChild(ms);
      container.appendChild(lane);
    });
  }

  function formatValue(outcome) {
    if (!outcome.ok) {
      const err = outcome.error || {};
      return `${err.type || "Error"}: ${err.message || ""}`;
    }
    if (outcome.value === undefined) return "(value omitted)";
    if (typeof outcome.value === "string") return outcome.value;
    return JSON.stringify(outcome.value);
  }

  function renderOutcomes() {
    const tbody = $("outcomes-body");
    tbody.textContent = "";
    if (!state.report) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "empty-cell";
      td.textContent = state.items.length ? "Waiting for batch completion..." : "No batch run yet.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    state.report.outcomes.forEach((outcome) => {
      const tr = document.createElement("tr");

      const tdIdx = document.createElement("td");
      tdIdx.className = "mono-cell";
      tdIdx.textContent = String(outcome.index);

      const tdItem = document.createElement("td");
      tdItem.className = "mono-cell";
      tdItem.textContent = outcome.item !== undefined ? String(outcome.item) : state.items[outcome.index] || "";

      const tdStatus = document.createElement("td");
      const pill = document.createElement("span");
      const isSkipped = !outcome.ok && outcome.error?.type === "Skipped";
      const cls = outcome.ok ? "ok" : isSkipped ? "skipped" : "fail";
      pill.className = `pill pill-${cls}`;
      pill.textContent = cls;
      tdStatus.appendChild(pill);

      const tdAttempts = document.createElement("td");
      tdAttempts.className = "mono-cell";
      tdAttempts.textContent = String(outcome.attempts);

      const tdDur = document.createElement("td");
      tdDur.className = "mono-cell";
      tdDur.textContent = `${outcome.duration_ms.toFixed(1)} ms`;

      const tdDetail = document.createElement("td");
      tdDetail.className = "mono-cell detail-cell";
      tdDetail.textContent = formatValue(outcome);

      tr.append(tdIdx, tdItem, tdStatus, tdAttempts, tdDur, tdDetail);
      tbody.appendChild(tr);
    });
  }

  function renderEvents() {
    const log = $("events-log");
    log.textContent = "";
    const filtered = state.events.filter(
      (ev) => state.eventFilter === "all" || ev.event === state.eventFilter
    );
    if (!filtered.length) {
      const empty = document.createElement("span");
      empty.className = "muted";
      empty.textContent = "No matching events.";
      log.appendChild(empty);
      return;
    }
    filtered.forEach((ev) => {
      const row = document.createElement("div");
      row.className = "event-line";

      const time = document.createElement("span");
      time.className = "event-time";
      time.textContent = `${ev.elapsed_ms.toFixed(0)}ms`;

      const pill = document.createElement("span");
      pill.className = `pill pill-${ev.event}`;
      pill.textContent = ev.event;

      const text = document.createElement("span");
      const { elapsed_ms, ...raw } = ev;
      text.textContent = JSON.stringify(raw);

      row.append(time, pill, text);
      log.appendChild(row);
    });
    log.scrollTop = log.scrollHeight;
  }

  function renderJsonReport() {
    const code = $("report-json").querySelector("code");
    if (!state.report) {
      code.textContent = "// Run a batch to inspect Report.to_dict()";
      return;
    }
    code.textContent = JSON.stringify(state.report, null, 2);
  }

  function updateMetrics(statusLabel, statusClass) {
    const st = $("stat-status");
    st.textContent = statusLabel;
    st.className = "metric-value" + (statusClass ? ` ${statusClass}` : "");

    if (state.report) {
      $("stat-ok").textContent = `${state.report.succeeded} / ${state.report.total}`;
      $("stat-fail").textContent = `${state.report.failed} / ${state.report.skipped ?? 0}`;
      $("stat-duration").textContent = `${state.report.duration_ms.toFixed(0)} ms`;
      $("stat-peak").textContent = `${state.report.peak_in_flight ?? state.peakInFlight} / ${state.report.concurrency}`;
    } else {
      $("stat-ok").textContent = `0 / ${state.items.length}`;
      $("stat-fail").textContent = "0 / 0";
      $("stat-duration").textContent = `${Math.round(state.maxElapsedMs)} ms`;
      $("stat-peak").textContent = `${state.peakInFlight} / ${$("ctrl-concurrency").value}`;
    }
  }

  function showError(msg) {
    const el = $("run-error");
    if (!msg) {
      el.classList.add("hidden");
      el.textContent = "";
    } else {
      el.textContent = msg;
      el.classList.remove("hidden");
    }
  }

  function handleSseMessage(eventName, payload) {
    if (eventName === "meta") {
      state.items = payload.items;
      renderTimeline();
      return;
    }
    if (eventName === "event") {
      state.events.push(payload);
      state.maxElapsedMs = Math.max(state.maxElapsedMs, payload.elapsed_ms || 0);
      renderEvents();
      return;
    }
    if (eventName === "span") {
      const existing = state.spans.find(
        (s) => s.index === payload.index && s.attempt === payload.attempt
      );
      if (existing) {
        Object.assign(existing, payload);
      } else {
        state.spans.push(payload);
      }
      state.peakInFlight = Math.max(state.peakInFlight, payload.peak_in_flight || 0);
      state.maxElapsedMs = Math.max(state.maxElapsedMs, payload.end_ms ?? payload.start_ms ?? 0);
      renderTimeline();
      updateMetrics("Running", "status-running");
      return;
    }
    if (eventName === "report") {
      state.report = payload;
      state.maxElapsedMs = Math.max(state.maxElapsedMs, payload.duration_ms || 0);
      renderTimeline();
      renderOutcomes();
      renderJsonReport();
      if (payload.ok) {
        updateMetrics("All ok", "status-ok");
      } else if (payload.stopped_early) {
        updateMetrics("Stopped early", "status-fail");
      } else {
        updateMetrics("Partial fail", "status-fail");
      }
      return;
    }
    if (eventName === "error") {
      showError(payload.error || "Batch failed unexpectedly");
      updateMetrics("Error", "status-fail");
    }
  }

  async function runBatch() {
    if (state.abortController) {
      state.abortController.abort();
    }
    const cfg = getConfig();
    if (!cfg.items.length) {
      showError("Add at least one item before running.");
      return;
    }

    showError("");
    state.items = cfg.items;
    state.spans = [];
    state.events = [];
    state.report = null;
    state.maxElapsedMs = 80;
    state.peakInFlight = 0;
    renderTimeline();
    renderOutcomes();
    renderEvents();
    renderJsonReport();
    updateMetrics("Running", "status-running");

    const controller = new AbortController();
    state.abortController = controller;
    $("run-btn").disabled = true;
    $("stop-btn").disabled = false;

    try {
      const response = await fetch("/api/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(cfg),
        signal: controller.signal,
      });
      if (!response.ok) {
        let message = `HTTP ${response.status}`;
        try {
          const data = await response.json();
          if (data.error) message = data.error;
        } catch {
          // keep HTTP status text
        }
        throw new Error(message);
      }

      const reader = response.body.getReader();
      let receivedResult = false;
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) {
          if (!receivedResult && !controller.signal.aborted) {
            throw new Error("Connection closed before the batch report arrived.");
          }
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        let boundary = buffer.indexOf("\n\n");
        while (boundary !== -1) {
          const chunk = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          let eventName = "message";
          const dataLines = [];
          chunk.split(/\r?\n/).forEach((line) => {
            if (line.startsWith("event:")) eventName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
          });
          if (dataLines.length) {
            handleSseMessage(eventName, JSON.parse(dataLines.join("\n")));
            if (eventName === "report" || eventName === "error") receivedResult = true;
          }
          boundary = buffer.indexOf("\n\n");
        }
      }
    } catch (err) {
      if (err.name === "AbortError") {
        updateMetrics("Cancelled", "");
      } else {
        showError(err.message || String(err));
        updateMetrics("Error", "status-fail");
      }
    } finally {
      if (state.abortController === controller) {
        state.abortController = null;
      }
      $("run-btn").disabled = false;
      $("stop-btn").disabled = true;
    }
  }

  async function copyText(button, text) {
    try {
      await navigator.clipboard.writeText(text);
      const old = button.textContent;
      button.textContent = "Copied!";
      setTimeout(() => {
        button.textContent = old;
      }, 1200);
    } catch {
      showError("Clipboard copy failed in this browser context.");
    }
  }

  function wireTabs() {
    document.querySelectorAll("[data-hero-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("[data-hero-tab]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const mode = btn.dataset.heroTab;
        $("hero-code-py").classList.toggle("hidden", mode !== "py");
        $("hero-code-cli").classList.toggle("hidden", mode !== "cli");
      });
    });

    document.querySelectorAll("[data-result-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("[data-result-tab]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const tab = btn.dataset.resultTab;
        $("tab-outcomes").classList.toggle("hidden", tab !== "outcomes");
        $("tab-events").classList.toggle("hidden", tab !== "events");
        $("tab-json").classList.toggle("hidden", tab !== "json");
        $("json-actions").classList.toggle("hidden", tab !== "json");
      });
    });

    document.querySelectorAll("[data-snippet-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("[data-snippet-tab]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.snippetTab = btn.dataset.snippetTab;
        syncOutputs();
      });
    });

    document.querySelectorAll("[data-event-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("[data-event-filter]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.eventFilter = btn.dataset.eventFilter;
        renderEvents();
      });
    });

    document.querySelectorAll(".stage").forEach((el) => {
      const activate = () => setStage(el.dataset.stage);
      el.addEventListener("click", activate);
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          activate();
        }
      });
    });
  }

  async function init() {
    initTheme();
    wireTabs();
    setStage("input");

    [
      "ctrl-concurrency",
      "ctrl-timeout",
      "ctrl-retries",
      "ctrl-backoff",
      "ctrl-fail-fast",
      "ctrl-max-failures",
      "ctrl-items",
    ].forEach((id) => {
      $(id).addEventListener("input", syncOutputs);
      $(id).addEventListener("change", syncOutputs);
    });

    $("run-btn").addEventListener("click", runBatch);
    $("stop-btn").addEventListener("click", () => state.abortController?.abort());
    $("copy-snippet-btn").addEventListener("click", () =>
      copyText($("copy-snippet-btn"), $("live-snippet").querySelector("code").textContent)
    );
    $("copy-report-btn").addEventListener("click", () => {
      if (state.report) {
        copyText($("copy-report-btn"), JSON.stringify(state.report, null, 2));
      }
    });
    $("download-report-btn").addEventListener("click", () => {
      if (!state.report) return;
      const blob = new Blob([JSON.stringify(state.report, null, 2) + "\n"], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `trawl-${state.activePreset}.report.json`;
      a.click();
      URL.revokeObjectURL(url);
    });

    try {
      const res = await fetch("/api/meta");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const meta = await res.json();
      $("version-badge").textContent = `v${meta.version}`;
      state.presets = meta.presets;
      selectPreset(state.presets[0].id);
    } catch (err) {
      showError(`Failed to load UI metadata: ${err.message}`);
    }
  }

  init();
})();
