const $ = (selector) => document.querySelector(selector);
let latest = null;

function number(value) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function ageLabel(timestamp, nowSeconds = Math.floor(Date.now() / 1000)) {
  if (timestamp == null || timestamp === "" || !Number.isFinite(Number(timestamp))) return "no successful sync yet";
  const seconds = Math.max(0, nowSeconds - Number(timestamp));
  if (seconds < 60) return "less than a minute ago";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? "" : "s"} ago`;
  const hours = Math.floor(minutes / 60);
  return `${hours} hour${hours === 1 ? "" : "s"} ago`;
}

function careSummaryState(summary = {}) {
  const total = number(summary.total);
  const completed = number(summary.completed);
  const refused = number(summary.refused);
  const skipped = number(summary.skipped);
  const missed = number(summary.missed);
  const remaining = number(summary.remaining);
  const overdue = number(summary.overdue);
  const percent = total ? Math.round((completed / total) * 100) : null;
  const isSettled = remaining === 0;
  const isComplete = total > 0 && completed === total && skipped === 0 && missed === 0;

  let headline;
  if (remaining > 0) {
    headline = `${remaining} care task${remaining === 1 ? "" : "s"} remaining`;
  } else if (total === 0) {
    headline = "No care scheduled today";
  } else if (isComplete) {
    headline = `Today's care is complete${refused ? ` · ${refused} refusal${refused === 1 ? "" : "s"} recorded` : ""}`;
  } else {
    const dispositions = [
      missed ? `${missed} missed` : "",
      skipped ? `${skipped} skipped` : "",
    ].filter(Boolean).join(" · ");
    headline = `Today's list is settled${dispositions ? ` · ${dispositions}` : ""}`;
  }
  if (overdue) headline += ` · ${overdue} overdue`;

  let emptyMessage;
  if (total === 0) {
    emptyMessage = "No care is scheduled for today.";
  } else if (isComplete) {
    emptyMessage = "Everything scheduled for today is complete.";
  } else {
    const parts = [
      completed ? `${completed} complete` : "",
      missed ? `${missed} missed` : "",
      skipped ? `${skipped} skipped` : "",
    ].filter(Boolean).join(" · ");
    emptyMessage = `Today's list is settled${parts ? ` — ${parts}` : ""}. Nothing remains actionable.`;
  }

  return {
    total, completed, refused, skipped, missed, remaining, overdue,
    percent, isSettled, isComplete, headline, emptyMessage,
  };
}

/**
 * One source-of-truth for the banner, headline, ticker, and task panel.
 * A cached Shed payload is useful diagnostic state, but it is not live data.
 */
function dashboardState(data, nowSeconds = Math.floor(Date.now() / 1000)) {
  const counts = data?.bask?.counts || {};
  const alert = number(counts.warning) + number(counts.danger);
  const stale = number(counts.stale);
  const noData = number(counts.no_data);
  const unconfigured = number(counts.no_ranges);
  const uncertain = stale + noData + unconfigured;
  const green = number(counts.ok);
  const shed = data?.shed || {};

  let shedStatus = "live";
  if (!shed.configured) shedStatus = "unconfigured";
  else if (!shed.available) shedStatus = shed.data ? "stale" : "offline";
  else if (!shed.data) shedStatus = "syncing";

  let climatePart;
  if (alert && uncertain) {
    climatePart = `${alert} climate alert${alert === 1 ? "" : "s"} · ${uncertain} waiting for data or setup`;
  } else if (alert) {
    climatePart = `${alert} enclosure${alert === 1 ? "" : "s"} need climate attention`;
  } else if (uncertain) {
    climatePart = `${uncertain} enclosure${uncertain === 1 ? " is" : "s are"} waiting for data or setup`;
  } else if (green) {
    climatePart = "All configured climate targets look good";
  } else {
    climatePart = "No enclosure climate status is available";
  }

  let carePart;
  if (shedStatus === "live") {
    carePart = shed.data?.summary
      ? careSummaryState(shed.data.summary).headline
      : "Shed is syncing";
  } else if (shedStatus === "stale") {
    carePart = `Shed unavailable · last synced ${ageLabel(shed.last_success, nowSeconds)}`;
  } else if (shedStatus === "offline") {
    carePart = "Shed unavailable · no successful sync yet";
  } else if (shedStatus === "unconfigured") {
    carePart = "Shed is not connected";
  } else {
    carePart = "Shed is syncing";
  }

  let connection = { className: "", label: "Live" };
  if (shedStatus === "unconfigured") connection = { className: "degraded", label: "Bask only" };
  else if (shedStatus === "stale" || shedStatus === "offline") connection = { className: "degraded", label: "Shed offline" };
  else if (shedStatus === "syncing") connection = { className: "degraded", label: "Syncing" };
  else if (stale || noData) connection = { className: "degraded", label: "Waiting on data" };
  else if (unconfigured) connection = { className: "degraded", label: "Setup needed" };

  return { alert, stale, noData, unconfigured, uncertain, green, shedStatus,
    climatePart, carePart, connection };
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;",
  }[char]));
}

function timeGreeting(hour) {
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

function updateClock() {
  const now = new Date();
  $("#clock").textContent = now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  $("#date").textContent = now.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
  $("#greeting").textContent = `${timeGreeting(now.getHours())} in the animal room.`;
}

function formatReading(sensor, kind) {
  if (!sensor || sensor[kind] == null) return "—";
  if (kind === "temp") return `${Math.round(sensor.temp)}°`;
  return `${Math.round(sensor.humidity)}%`;
}

function renderBask(bask) {
  const counts = bask.counts || {};
  const alert = number(counts.warning) + number(counts.danger);
  const waiting = number(counts.stale) + number(counts.no_data) + number(counts.no_ranges);
  $("#bask-counts").innerHTML = `
    <div class="metric good"><strong>${counts.ok || 0}</strong><span>Green</span></div>
    <div class="metric attention"><strong>${alert}</strong><span>Alert</span></div>
    <div class="metric offline"><strong>${waiting}</strong><span>Waiting</span></div>`;

  $("#enclosures").innerHTML = (bask.enclosures || []).map((enc) => {
    const warmBad = enc.warm && !enc.warm_temp_ok;
    const coolBad = enc.cool && !enc.cool_temp_ok;
    const humiditySensor = enc.cool || enc.warm;
    return `<article class="enclosure ${escapeHtml(enc.status)}">
      <div>
        <div class="enc-head"><h3>${escapeHtml(enc.name)}</h3><span class="status-dot"></span></div>
        <p class="species">${escapeHtml(enc.species_name || "No species profile")}</p>
      </div>
      <div class="readings">
        <div class="reading ${enc.warm ? (warmBad ? "bad" : "") : "missing"}"><strong>${formatReading(enc.warm, "temp")}</strong><span>Warm</span></div>
        <div class="reading ${enc.cool ? (coolBad ? "bad" : "") : "missing"}"><strong>${formatReading(enc.cool, "temp")}</strong><span>Cool</span></div>
        <div class="reading ${humiditySensor ? (!enc.humidity_ok ? "bad" : "") : "missing"}"><strong>${formatReading(humiditySensor, "humidity")}</strong><span>Humidity</span></div>
      </div>
    </article>`;
  }).join("") || `<div class="empty">No enclosures are configured in Bask.</div>`;
}

function renderShed(shed) {
  const panel = document.querySelector(".shed-panel");
  const reset = (message) => {
    panel?.classList.add("degraded");
    $("#task-ring strong").textContent = "—";
    $("#task-ring span").textContent = "done";
    $("#task-progress").style.width = "0%";
    $("#task-metrics").innerHTML = "";
    $("#task-list").innerHTML = `<div class="empty degraded-message">${message}</div>`;
  };
  if (!shed.configured) {
    reset("Connect Shed to show today’s care.");
    return;
  }
  if (!shed.available || !shed.data) {
    const last = shed.last_success ? `<br>Last successful sync: ${escapeHtml(ageLabel(shed.last_success))}.` : "";
    reset(`Shed is temporarily unavailable.${last}<br>Last-known tasks are hidden so they are not mistaken for live care.`);
    return;
  }

  panel?.classList.remove("degraded");

  const data = shed.data;
  const summary = careSummaryState(data.summary);
  $("#task-ring strong").textContent = summary.percent == null ? "—" : `${summary.percent}%`;
  $("#task-ring span").textContent = summary.percent == null ? "scheduled" : "done";
  $("#task-progress").style.width = `${summary.percent ?? 0}%`;
  const refusedLabel = summary.refused
    ? `Complete · ${summary.refused} refused`
    : "Complete";
  $("#task-metrics").innerHTML = `
    <div class="task-metric"><strong>${summary.completed}</strong><span>${refusedLabel}</span></div>
    <div class="task-metric missed"><strong>${summary.missed}</strong><span>Missed</span></div>
    <div class="task-metric"><strong>${summary.skipped}</strong><span>Skipped</span></div>
    <div class="task-metric"><strong>${summary.remaining}</strong><span>Remaining</span></div>
    <div class="task-metric overdue"><strong>${summary.overdue}</strong><span>Overdue</span></div>`;

  const combined = [
    ...data.overdue.map((task) => ({ ...task, overdue: true })),
    ...data.tasks.map((task) => ({ ...task, overdue: false })),
  ];
  const visible = combined.slice(0, 9);
  $("#task-list").innerHTML = visible.length
    ? visible.map((task) => {
        // Lead with the animal (like Shed's own list) so the panel doesn't read as a
        // stack of identical task titles; show the specific task + guidance beneath.
        const title = (task.title || "").trim();
        const detail = (task.details || "").trim();
        const lower = (value) => value.toLowerCase();
        const sub = title && detail && !lower(detail).includes(lower(title)) && !lower(title).includes(lower(detail))
          ? `${title} · ${detail}`
          : (detail || title || task.taskType || "");
        const right = task.overdue ? `overdue · ${task.dueDate}` : (task.species || "");
        return `<article class="task-item ${task.overdue ? "overdue" : ""}">
          <span class="bar"></span>
          <div class="task-copy">
            <h3>${escapeHtml(task.animalName)}</h3>
            <p>${escapeHtml(sub)}</p>
          </div>
          <span class="task-animal">${escapeHtml(right)}</span>
        </article>`;
      }).join("") + (combined.length > visible.length
        ? `<div class="more-tasks">+ ${combined.length - visible.length} more in Shed</div>` : "")
    : `<div class="empty">${escapeHtml(summary.emptyMessage)}</div>`;
}

function listNames(names) {
  const unique = [...new Set(names.filter(Boolean))];
  if (!unique.length) return "";
  if (unique.length === 1) return unique[0];
  if (unique.length === 2) return `${unique[0]} and ${unique[1]}`;
  if (unique.length <= 4) return `${unique.slice(0, -1).join(", ")}, and ${unique.at(-1)}`;
  return `${unique.slice(0, 3).join(", ")}, and ${unique.length - 3} more`;
}

// Rotate flavor lines slowly (~20 min buckets) so the ticker text stays put long
// enough to scroll all the way through instead of flickering every refresh.
function rotate(options) {
  return options[Math.floor(Date.now() / 1200000) % options.length];
}

const lowerFirst = (value) => (value ? value.charAt(0).toLowerCase() + value.slice(1) : value);

function buildMessages(data) {
  const bask = data.bask || {};
  const enclosures = bask.enclosures || [];
  const counts = bask.counts || {};
  const messages = [];
  const hour = new Date().getHours();

  const attention = enclosures.filter((enc) => enc.status === "warning" || enc.status === "danger");
  const waiting = enclosures.filter((enc) => enc.status === "stale" || enc.status === "no_data" || enc.status === "no_ranges");
  const okCount = counts.ok || 0;

  // ── How the room's feeling ──
  if (!attention.length && !waiting.length && okCount) {
    messages.push(rotate([
      `Everything's cozy — all ${okCount} enclosures are right where they should be. 🌿`,
      `The whole room's dialed in. Every habitat is sitting in its happy range.`,
      `All green in here. Temps and humidity are on point across the board.`,
      `Nothing to fuss over — every enclosure is comfortable right now.`,
    ]));
  } else {
    if (attention.length) {
      const names = listNames(attention.map((enc) => enc.name));
      messages.push(attention.length === 1
        ? `${names}'s enclosure could use a peek — it's drifted out of range.`
        : `A few want a look: ${names} have wandered out of range.`);
    }
    if (waiting.length) {
      const names = listNames(waiting.map((enc) => enc.name));
      messages.push(waiting.length === 1
        ? `Still waiting to hear from ${names}'s sensor.`
        : `Waiting on fresh readings from ${names}.`);
    }
    if (okCount) messages.push(`The other ${okCount} are sitting pretty. 🌿`);
  }

  // ── Care, in plain language ──
  const state = dashboardState(data);
  const shed = state.shedStatus === "live" ? data.shed?.data : null;
  if (shed) {
    const care = careSummaryState(shed.summary);
    const { remaining, overdue, completed, total, refused, skipped, missed } = care;
    const tasks = shed.tasks || [];
    const overdueTasks = shed.overdue || [];

    if (!remaining && !overdue) {
      if (total === 0) {
        messages.push(`Nothing is scheduled in Shed today.`);
      } else if (care.isComplete) {
        messages.push(rotate([
          `Every bit of today's care is done — nicely handled. 🎉`,
          `Today's list is all checked off. The critters are set.`,
          `Care's all caught up. Everybody's been looked after today.`,
        ]));
      } else {
        const dispositions = [
          missed ? `${missed} missed` : "",
          skipped ? `${skipped} skipped` : "",
        ].filter(Boolean).join(" and ");
        messages.push(`Today's list is settled with ${dispositions}; no care tasks remain actionable.`);
      }
    } else {
      if (remaining) {
        const next = tasks[0];
        messages.push(next
          ? `${remaining} to go today — next up is ${lowerFirst(next.title)} for ${next.animalName}.`
          : `${remaining} more ${remaining === 1 ? "thing" : "things"} on today's care list.`);
      }
      if (overdue) {
        const who = listNames(overdueTasks.map((task) => task.animalName));
        messages.push(who
          ? `Don't forget ${who} from earlier — still waiting on you.`
          : `${overdue} ${overdue === 1 ? "task is" : "tasks are"} carried over from earlier.`);
      }
    }
    if (total && completed) {
      messages.push(`${completed} of ${total} scheduled care tasks completed${refused ? `, including ${refused} refused feeding${refused === 1 ? "" : "s"}` : ""}.`);
    }
    if ((remaining || overdue) && (missed || skipped)) {
      const dispositions = [
        missed ? `${missed} missed` : "",
        skipped ? `${skipped} skipped` : "",
      ].filter(Boolean).join(" · ");
      messages.push(`${dispositions} on today's list; those are settled and are not shown as work still due.`);
    }

    const hungry = listNames(tasks
      .filter((task) => /feed|salad|insect|cgd|smoothie|rat|mouse|dubia|worm/i.test(`${task.taskType} ${task.title}`))
      .map((task) => task.animalName));
    if (hungry) messages.push(`Still owe dinner to ${hungry}.`);
  } else if (data.shed?.configured) {
    const last = data.shed.last_success ? ` Last successful sync was ${ageLabel(data.shed.last_success)}.` : "";
    messages.push(`Shed's unavailable right now — cached care tasks are hidden.${last}`);
  }

  // ── The room itself (Cielo, when connected) ──
  const climate = bask.room_climate;
  // `available` is not a field Cielo's public_status has ever emitted — it
  // publishes configured/selected/stale/error plus the device state, where
  // reachability is `online`. This condition was therefore never true, and the
  // room-climate line never appeared.
  if (climate?.configured && climate.online !== false && !climate.stale && !climate.error && climate.temperature != null) {
    messages.push(`The room itself is a comfy ${Math.round(climate.temperature)}°${climate.humidity != null ? ` at ${Math.round(climate.humidity)}% humidity` : ""}.`);
  }

  const humidifier = bask.humidifier;
  if (humidifier?.configured) {
    const lowWater = humidifier.water_lacks === true || String(humidifier.water_lacks).toLowerCase() === "on";
    if (lowWater) {
      messages.push(`The animal-room humidifier needs a water refill. 💧`);
    } else if (humidifier.error || humidifier.stale || humidifier.online === false) {
      messages.push(`The animal-room humidifier status needs a quick check.`);
    } else if (humidifier.humidity != null) {
      const mode = humidifier.power ? ` and running${humidifier.mode ? ` in ${humidifier.mode} mode` : ""}` : " and currently off";
      messages.push(`Room humidity is ${Math.round(humidifier.humidity)}%${mode}.`);
    }
  }

  // ── A warm sign-off so it never reads purely as a status printout ──
  messages.push(rotate([
    hour < 12 ? `Morning, keepers — hope everybody slept well. 🦎`
      : hour < 17 ? `Hope the afternoon's treating the crew well. 🐢`
      : `Winding down for the evening — sweet dreams, critters. 🌙`,
    `Thanks for keeping this little room running. 💚`,
  ]));

  return messages;
}

// Read-only ceiling-fan chip. The fan cannot report back, so this is what Bask
// last sent it; controls stay on the keeper-gated Bask dashboard.
function fanStatusText(fan) {
  if (!fan?.configured) return null;
  if (!fan.online) return "🌀 Fan service offline";
  const parts = [
    fan.speed == null ? null : `${fan.auto ? "Auto " : ""}${fan.speed === 0 ? (fan.auto ? "fan off" : "Fan off") : `${fan.auto ? "fan" : "Fan"} speed ${fan.speed}`}`,
    fan.light == null ? null : fan.light ? "light on" : "light off",
    fan.speed > 0 && fan.direction ? fan.direction : null,
  ].filter(Boolean);
  return `🌀 ${parts.length ? parts.join(" · ") : "Ceiling fan ready"}`;
}

function renderFan(fan) {
  const el = $("#fan-status");
  if (!el) return;
  const text = fanStatusText(fan);
  el.hidden = text == null;
  if (text == null) return;
  el.textContent = text;
  el.className = `fan-status${fan.online ? "" : " offline"}`;
}

function render(data) {
  latest = data;
  renderBask(data.bask);
  renderFan(data.bask?.fan);
  renderShed(data.shed);
  const messages = buildMessages(data);
  const tickerHtml = messages.map((message) => `<span>${escapeHtml(message)}</span>`).join("");
  const track = $("#ticker-track");
  // Only rebuild when the text actually changes — otherwise every 15s refresh
  // restarts the scroll animation and it never gets past the first message.
  if (track.dataset.content !== tickerHtml) {
    track.innerHTML = tickerHtml;
    track.dataset.content = tickerHtml;
  }
  const state = dashboardState(data);
  $("#summary").textContent = `${state.climatePart} · ${state.carePart}`;
  $("#connection").className = `connection ${state.connection.className}`.trim();
  $("#connection").innerHTML = `<span></span> ${escapeHtml(state.connection.label)}`;
  $("#last-updated").textContent = `Updated ${new Date(data.generated_at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
}

async function refresh() {
  try {
    const response = await fetch("/api/room-dashboard", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    render(await response.json());
  } catch (error) {
    console.error(error);
    $("#connection").classList.add("offline");
    $("#connection").innerHTML = "<span></span> Reconnecting";
    if (!latest) $("#summary").textContent = "The dashboard is reconnecting…";
  }
}

// ── Kiosk night blackout (explicit opt-in) ──────────────────────────────────
// /room.html is a normal page: phones and laptops see the live dashboard at all
// hours. The black-out below applies ONLY to the wall-display kiosk, which opts
// in with `?kiosk=1` on its URL (kiosk.sh loads /room.html?kiosk=1). An optional
// `night=START-END` (24h hours, e.g. `night=20-8`) overrides the default 20:00-
// 08:00 animal night; the window may wrap midnight.
//
// TODO: take the schedule from the room's own config (settings.day_start_hour /
// day_end_hour) and its timezone instead of query params + the kiosk's local
// clock. /api/room-dashboard is a strict public allowlist that does not carry
// either yet, so for now the kiosk's system timezone (the Pi's, which is the
// same clock its photoperiod reconciler uses) decides.
const KIOSK_DEFAULT_NIGHT_START = 20;
const KIOSK_DEFAULT_DAY_START = 8;

function kioskSettings(search = "") {
  let params;
  try {
    params = new URLSearchParams(search || "");
  } catch (error) {
    params = new URLSearchParams("");
  }
  const flag = String(params.get("kiosk") || "").trim().toLowerCase();
  const enabled = flag === "1" || flag === "true" || flag === "yes" || flag === "on";
  let nightStart = KIOSK_DEFAULT_NIGHT_START;
  let dayStart = KIOSK_DEFAULT_DAY_START;
  const match = /^(\d{1,2})-(\d{1,2})$/.exec(String(params.get("night") || "").trim());
  if (match) {
    const start = Number(match[1]);
    const end = Number(match[2]);
    // An empty (start == end) or out-of-range window is ignored, not honoured.
    if (start < 24 && end < 24 && start !== end) {
      nightStart = start;
      dayStart = end;
    }
  }
  return { enabled, nightStart, dayStart };
}

// True when `hour` (0-23) falls in the night window [nightStart, dayStart).
// nightStart > dayStart is the usual overnight window that wraps midnight.
function isNightHour(hour, nightStart = KIOSK_DEFAULT_NIGHT_START, dayStart = KIOSK_DEFAULT_DAY_START) {
  if (nightStart > dayStart) return hour >= nightStart || hour < dayStart;
  return hour >= nightStart && hour < dayStart;
}

if (typeof document !== "undefined") {
  const kiosk = kioskSettings(typeof location !== "undefined" ? location.search : "");

  let clockTimer = null;
  let refreshTimer = null;
  const startTimers = () => {
    if (!clockTimer) clockTimer = setInterval(updateClock, 1000);
    if (!refreshTimer) refreshTimer = setInterval(refresh, 15000);
  };
  const stopTimers = () => {
    clearInterval(clockTimer);
    clearInterval(refreshTimer);
    clockTimer = null;
    refreshTimer = null;
  };

  if (!kiosk.enabled) {
    // Ordinary visitor: always the live dashboard, day or night.
    updateClock();
    refresh();
    startTimers();
  } else {
    // The wall display is dark during the animals' night. Powering the panel
    // off at the compositor is not enough on its own: a kiosk that keeps
    // repainting (the clock ticks every second) makes wlroots re-power a
    // DPMS-slept output within seconds. So at night we STOP all rendering,
    // pause every CSS animation (room.css `.kiosk-night`), and cover the screen
    // with a static black layer. With no new frames the host's `wlopm --off`
    // can stick; if the panel is ever briefly re-powered it shows only black.
    // This is a best-effort darkening, not a guarantee of a dark backlight.
    let nightCover = null;
    let night = null; // unknown until the first applyPhase()

    const showCover = (on) => {
      if (on) {
        document.body.classList.add("kiosk-night");
        if (!nightCover) {
          nightCover = document.createElement("div");
          nightCover.id = "night-cover";
          nightCover.style.cssText = "position:fixed;inset:0;background:#000;z-index:2147483647";
          document.body.appendChild(nightCover);
        }
      } else {
        document.body.classList.remove("kiosk-night");
        if (nightCover) {
          nightCover.remove();
          nightCover = null;
        }
      }
    };

    const applyPhase = () => {
      const now = isNightHour(new Date().getHours(), kiosk.nightStart, kiosk.dayStart);
      if (now === night) return; // no change -> no DOM mutation -> no repaint
      night = now;
      if (now) {
        stopTimers();
        showCover(true);
      } else {
        showCover(false);
        updateClock();
        refresh();
        startTimers();
      }
    };

    applyPhase();
    // Low-frequency watcher. It only touches the DOM when the phase flips, so at
    // night it produces no frames and the panel can stay powered down; by day the
    // 1s clock and 15s refresh timers above do the repainting.
    setInterval(applyPhase, 60000);
  }
}

if (typeof module !== "undefined") {
  module.exports = { ageLabel, careSummaryState, dashboardState, buildMessages, kioskSettings, isNightHour, fanStatusText };
}
