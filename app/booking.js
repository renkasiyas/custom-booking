"use strict";
const $ = id => document.getElementById(id);
const zone = $("zone");
const weekCount = Number($("picker").dataset.weeks);
const showWeekends = $("picker").dataset.weekends === "true";
let weekStart;
const local = Intl.DateTimeFormat().resolvedOptions().timeZone;
const zones = new Set([local, document.body.dataset.zone, "UTC", ...(Intl.supportedValuesOf?.("timeZone") || [])]);
for (const id of zones) zone.add(new Option(id.replaceAll("_", " "), id));

let slots = [], selectedDay, firstTime, chosen, meeting, pending = false;
let token = location.hash.slice(1);
const status = message => { $("status").textContent = message; };
const fmt = (seconds, options, locale = "en-US") =>
  new Intl.DateTimeFormat(locale, {timeZone: zone.value, ...options}).format(seconds * 1000);
const dayKey = time => fmt(time, {year:"numeric", month:"2-digit", day:"2-digit"}, "sv-SE");
const clock = time => fmt(time, {hour:"numeric", minute:"2-digit"}).replace(/\s/g, "\u00a0");
const dateText = time => fmt(time, {weekday:"long", month:"long", day:"numeric", year:"numeric"});
const range = (time, end) => dateText(time) + "\n" + clock(time) + " – " +
  (dayKey(time) === dayKey(end) ? "" : dateText(end) + " ") + clock(end);

function show(view, message = "") {
  for (const id of ["picker", "review", "booked", "retry", "keep"]) $(id).hidden = id !== view;
  status(message);
}
function button(label, onClick) {
  const item = document.createElement("button");
  item.textContent = label;
  item.onclick = onClick;
  return item;
}

// UTC here represents a civil date, independent of the browser's time zone and DST.
const dayMs = 86400000;
const mondayIndex = date => (new Date(date).getUTCDay() + 6) % 7;
const visible = date => showWeekends || mondayIndex(date) < 5;

function calendarDays(dates) {
  if (weekCount) {
    const end = weekStart + (weekCount * 7 - (showWeekends ? 1 : 3)) * dayMs;
    $("month").textContent = new Intl.DateTimeFormat("en-US", {
      timeZone:"UTC", month:"short", day:"numeric", year:"numeric"
    }).formatRange(weekStart, end);
    return Array.from({length:weekCount * 7}, (_, i) => weekStart + i * dayMs).filter(visible);
  }
  const [year, month] = selectedDay.split("-").map(Number);
  $("month").textContent = fmt(firstTime, {month:"long", year:"numeric"});
  const months = [...new Set([...dates.keys()].map(key => key.slice(0,7)))];
  const index = months.indexOf(selectedDay.slice(0,7));
  for (const [id, offset] of [["prev",-1],["next",1]]) {
    const target = months[index + offset];
    $(id).disabled = !target;
    $(id).onclick = () => {
      selectedDay = [...dates.keys()].find(key => key.startsWith(target));
      renderPicker();
      $("days").querySelector('[aria-pressed="true"]').focus();
    };
  }
  const start = Date.UTC(year, month-1, 1);
  const count = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const days = Array.from({length:count}, (_, i) => start + i * dayMs).filter(visible);
  return [...Array(mondayIndex(days[0])).fill(null), ...days];
}

function renderPicker() {
  const dates = new Map();
  const formatter = new Intl.DateTimeFormat("sv-SE", {timeZone:zone.value,
    year:"numeric", month:"2-digit", day:"2-digit"});
  for (const t of slots) {
    const key = formatter.format(t * 1000);
    const day = Date.parse(key);
    if (!visible(day) || (weekCount && (day < weekStart || day >= weekStart + weekCount * 7 * dayMs))) continue;
    if (!dates.has(key)) dates.set(key, []);
    dates.get(key).push(t);
  }
  if (!dates.has(selectedDay)) selectedDay = dates.keys().next().value;
  const times = dates.get(selectedDay) || [];
  if (!times.length) {
    $("days").replaceChildren();
    $("times").replaceChildren();
    $("date").textContent = "";
    $("month").textContent = "No open times in this time zone.";
    for (const id of ["prev", "next"]) if ($(id)) $(id).disabled = true;
    return;
  }
  firstTime = times[0];
  $("date").textContent = fmt(firstTime, {weekday:"short", month:"short", day:"numeric"});
  $("days").replaceChildren();
  for (const day of calendarDays(dates)) {
    if (day === null) {
      $("days").append(document.createElement("span"));
      continue;
    }
    const date = new Date(day);
    const key = date.toISOString().slice(0,10);
    const item = button(date.getUTCDate(), () => {
      selectedDay = key;
      renderPicker();
      $("days").querySelector('[aria-pressed="true"]').focus({preventScroll:true});
      if (matchMedia("(max-width:40rem)").matches) $("date").scrollIntoView({block:"nearest"});
    });
    item.disabled = !dates.has(key);
    if (!item.disabled) {
      item.setAttribute("aria-pressed", key === selectedDay);
      item.setAttribute("aria-label", dateText(dates.get(key)[0]));
    }
    $("days").append(item);
  }
  $("times").replaceChildren(...times.map(t => {
    const item = button(clock(t), () => review(t));
    item.dataset.start = t;
    return item;
  }));
}

async function request(path, method = "GET", data) {
  const headers = {};
  if (path.startsWith("meeting")) headers.Authorization = "Bearer " + token;
  if (data) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {method, headers, body: JSON.stringify(data),
    signal: AbortSignal.timeout(45000)});
  if (response.status === 204) return;
  const payload = await response.json();
  if (!response.ok) throw Object.assign(new Error(payload.detail), {code:response.status, field:payload.field});
  if (path === "slots" && weekCount) {
    weekStart = Date.parse(response.headers.get("X-Booking-Week-Start"));
    if (!Number.isFinite(weekStart)) throw new Error("Missing calendar start");
  }
  return payload;
}

async function run(action) {
  if (pending) return;
  pending = true;
  $("flow").inert = true;
  $("retry").hidden = true;
  try {
    await action();
  } catch(error) {
    const message = error.code ? error.message : "Couldn’t reach the calendar. Check your connection and retry.";
    if (!meeting && [409,422].includes(error.code)) history.replaceState(null, "", location.pathname);
    if (error.code === 422 && !$("review").hidden) {
      status(message);
      $("flow").inert = false;
      $("form").elements.namedItem(error.field)?.focus();
    } else if (error.code === 409) {
      await loadSlots(message);
    } else if (error.code === 404 || error.code === 410) {
      show(null, message);
      $("status").append(" ", Object.assign(document.createElement("a"), {href:"./", textContent:"Book a new call"}));
    } else {
      status(message);
      if ($("review").hidden) {
        $("retry").hidden = false;
        $("retry").onclick = () => run(action);
      }
    }
  } finally {
    pending = false;
    $("flow").inert = false;
    if ($("status").textContent && document.activeElement === document.body) $("status").focus();
    else if (!$("booked").hidden) $("result").focus();
  }
}

function displaySlots(list, message = "") {
  slots = list;
  if (!slots.length) {
    show("retry", "No open times right now. Check again later or email me.");
    $("retry").onclick = () => run(() => loadSlots());
  } else {
    show("picker", message);
    renderPicker();
  }
  $("keep").hidden = !meeting;
}

async function loadSlots(message = "") {
  show(null, "Checking availability…");
  try {
    displaySlots(await request("slots"), message);
  } catch (error) {
    show("retry", "I can’t show live times right now. Try again or email me below.");
    $("keep").hidden = !meeting;
    $("retry").onclick = () => run(() => loadSlots(message));
  }
}

function review(t) {
  chosen = t;
  show("review");
  $("guest").hidden = !!meeting;
  $("guest").querySelectorAll("input, textarea").forEach(input => input.disabled = !!meeting);
  $("confirm").textContent = meeting ? "Reschedule call" : "Book call";
  $("when").textContent = range(t, t + Number(document.body.dataset.duration)*60);
  $("when").focus();
}
$("back").onclick = () => {
  selectedDay = dayKey(chosen);
  displaySlots(slots);
  $("times").querySelector(`[data-start="${chosen}"]`)?.focus();
};
zone.onchange = () => {
  if (!$("picker").hidden) {
    if (firstTime) selectedDay = dayKey(firstTime);
    renderPicker();
  } else if (!$("review").hidden) {
    $("when").textContent = range(chosen, chosen + Number(document.body.dataset.duration)*60);
  } else if (meeting) $("summary").textContent = range(meeting.start, meeting.end);
};

function booked(value) {
  meeting = value;
  show("booked");
  $("prompt").hidden = true;
  $("changes").hidden = value.start <= Date.now()/1000;
  $("result").textContent = value.meet ? "You’re booked" : "Waiting for Google Meet";
  $("summary").textContent = range(value.start, value.end);
  $("duration").textContent = (value.end - value.start)/60 + " min";
  $("hint").textContent = value.meet
    ? "Check your inbox for the invitation. Save this private link to reschedule or cancel."
    : "Google Calendar has the event. Check again for the video link before booking another call.";
  $("meet").hidden = !value.meet;
  if (value.meet) $("meet").href = value.meet;
  else {
    $("retry").hidden = false;
    $("retry").onclick = () => run(refreshMeeting);
  }
}
async function refreshMeeting() {
  status("Checking Google Meet…");
  booked(await request("meeting/conference", "POST"));
}

async function lookup() {
  show(null, "Checking your booking…");
  booked(await request("meeting"));
}

$("form").onsubmit = event => {
  event.preventDefault();
  if (!token) token = Array.from(crypto.getRandomValues(new Uint8Array(32)),
    x => x.toString(16).padStart(2,"0")).join("");
  const data = {...Object.fromEntries(new FormData(event.target)), start:chosen};
  const method = meeting ? "PUT" : "POST";
  run(async () => {
    status("Checking your time with Google Calendar…");
    // Retain the private link if Google accepts the write but the response is lost.
    history.replaceState(null, "", "#" + token);
    let value = await request("meeting", method, data);
    for (const wait of [600, 1500, 3000]) {
      if (value.meet) break;
      status("Google Calendar has your event. Waiting for the Meet link…");
      await new Promise(resolve => setTimeout(resolve, wait));
      value = await request("meeting");
    }
    booked(value);
  });
};
$("move").onclick = () => run(() => loadSlots());
$("keep").onclick = () => booked(meeting);
$("cancel").onclick = () => {
  $("changes").hidden = true;
  $("prompt").hidden = false;
  $("no").focus();
};
$("no").onclick = () => booked(meeting);
$("yes").onclick = () => run(async () => {
  await request("meeting","DELETE");
  history.replaceState(null, "", location.pathname);
  show(null, "Your call has been cancelled.");
  $("status").append(" ", Object.assign(document.createElement("a"), {href:"./",textContent:"Book another time"}));
});
$("copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText(location.href);
    status("Private booking link copied.");
  } catch {
    status("Copy the private link from your address bar.");
  }
};
if (token && !/^[a-f0-9]{64}$/.test(token)) {
  show(null, "This booking link is invalid.");
} else {
  run(token ? lookup : () => loadSlots());
}
