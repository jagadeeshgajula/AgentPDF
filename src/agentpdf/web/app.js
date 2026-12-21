"use strict";

const $ = (id) => document.getElementById(id);
const canvas = $("canvas");
const narrow = matchMedia("(max-width: 960px)");
const token = location.hash.slice(1);
history.replaceState(null, "", "/");

const cache = new Map();
const maxBytes = 32 * 1024 * 1024;
const maxEntries = 24;
let bytes = 0;
let state = null;
let selected = "";
let zoom = 0;
let comparing = false;
let removedId = "";
let lastEdit = null;
let latest = null;
let pending = null;
let painted = "";
let restart = false;
const mounts = new Map();
const visible = new Set();
const thumbJobs = new Map();

function make(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function request(path, signal) {
  return fetch(path, {
    headers: {Authorization: "Bearer " + token},
    cache: "no-store",
    credentials: "omit",
    referrerPolicy: "no-referrer",
    redirect: "error",
    signal
  });
}

function retain(key, blob, width, height) {
  const cost = blob.size + width * height * 4;
  if (cost > maxBytes || cache.has(key)) return;
  while (cache.size >= maxEntries || bytes + cost > maxBytes) {
    const oldest = cache.keys().next().value;
    bytes -= cache.get(oldest).cost;
    cache.delete(oldest);
  }
  cache.set(key, {blob, cost});
  bytes += cost;
  canvas.dataset.cacheBytes = bytes;
  canvas.dataset.cacheEntries = cache.size;
  canvas.dataset.peakBytes = Math.max(bytes, Number(canvas.dataset.peakBytes || 0));
  canvas.dataset.peakEntries = Math.max(cache.size, Number(canvas.dataset.peakEntries || 0));
}

async function picture(page, snapshot, width, alt, signal) {
  const pixels = Math.max(64, Math.min(2048, Math.ceil(width)));
  const key = page.key + ":" + pixels;
  const previous = cache.get(key);
  let blob;
  if (previous) {
    cache.delete(key);
    cache.set(key, previous);
    blob = previous.blob;
  } else {
    const result = await request("/page/" + snapshot + "/" + page.id + "/" + pixels, signal);
    if (!result.ok || result.headers.get("Content-Type") !== "image/png") {
      throw new Error("Page unavailable");
    }
    blob = await result.blob();
  }
  signal.throwIfAborted();
  const image = new Image();
  image.alt = alt;
  const url = URL.createObjectURL(blob);
  try {
    image.src = url;
    await image.decode();
    signal.throwIfAborted();
    retain(key, blob, image.naturalWidth, image.naturalHeight);
    return image;
  } finally {
    URL.revokeObjectURL(url);
  }
}

function cancelMini(id) {
  thumbJobs.get(id)?.abort();
  thumbJobs.delete(id);
}

function loadMini(id) {
  const item = mounts.get(id);
  if (!item || !visible.has(id) || $("pages").hidden || thumbJobs.has(id)) return;
  const {page, box} = item;
  if (box.dataset.key === page.key) return;
  const job = new AbortController();
  thumbJobs.set(id, job);
  picture(page, state.snapshot, 200, "", job.signal).then((image) => {
    if (job.signal.aborted) return;
    box.replaceChildren(image);
    box.dataset.key = page.key;
  }).catch(() => {
    if (!job.signal.aborted) setTimeout(() => loadMini(id), 1500);
  }).finally(() => {
    if (thumbJobs.get(id) === job) thumbJobs.delete(id);
  });
}

const observer = new IntersectionObserver((entries) => {
  for (const {target, isIntersecting} of entries) {
    const id = target.dataset.id;
    if (isIntersecting) {
      visible.add(id);
      loadMini(id);
    } else {
      visible.delete(id);
      cancelMini(id);
      const box = mounts.get(id)?.box;
      if (box) {
        box.replaceChildren();
        delete box.dataset.key;
      }
    }
  }
}, {root: $("thumbnails"), rootMargin: "140px 0px"});

function thumbnail(page) {
  const li = make("li");
  li.dataset.id = page.id;
  const button = make("button", "", "thumb");
  const box = make("span", "", "mini");
  const label = make("span");
  button.append(box, label);
  button.onclick = () => navigate(page.id);
  li.append(button);
  mounts.set(page.id, {li, button, box, label, page});
  observer.observe(li);
  return mounts.get(page.id);
}

function updateRail() {
  const ids = new Set(state.pages.map((page) => page.id));
  for (const [id, item] of mounts) {
    if (ids.has(id)) continue;
    cancelMini(id);
    observer.unobserve(item.li);
    item.li.remove();
    mounts.delete(id);
    visible.delete(id);
  }
  const list = $("thumbnails");
  const focused = document.activeElement;
  const scroll = list.scrollTop;
  state.pages.forEach((page, index) => {
    const item = mounts.get(page.id) || thumbnail(page);
    if (item.page.key !== page.key) cancelMini(page.id);
    item.page = page;
    const changed = lastEdit?.page_ids.includes(page.id);
    item.box.style.aspectRatio = page.w + " / " + page.h;
    item.label.textContent = index + 1;
    if (changed) item.label.append(make("span", "Changed", "changed"));
    item.button.setAttribute("aria-label", "Page " + (index + 1) + (changed ? ", changed" : ""));
    if (item.li !== list.children[index]) list.insertBefore(item.li, list.children[index] || null);
  });
  if (focused?.isConnected && list.contains(focused)) focused.focus({preventScroll: true});
  list.scrollTop = scroll;
  for (const id of visible) loadMini(id);
}

function activeIndex() {
  return state?.pages.findIndex((page) => page.id === selected) ?? -1;
}

function jumpTarget(event) {
  if (!event || !state?.pages.length) return null;
  const known = event.page_ids.find((id) => mounts.has(id));
  return known || null;
}

function controls(scrollToPage = false) {
  const index = activeIndex();
  const total = state?.pages.length || 0;
  if (document.activeElement !== $("number")) $("number").value = index + 1;
  $("total").textContent = total;
  $("count").textContent = total || "";
  $("back").disabled = index <= 0;
  $("forward").disabled = index === total - 1;
  $("number").disabled = !total;
  $("compare").disabled = !state?.previous;
  $("compare").setAttribute("aria-pressed", comparing);
  $("jump").disabled = !jumpTarget(lastEdit);
  $("removed").hidden = lastEdit?.operation !== "delete_page";
  if (!$("removed").hidden) {
    $("removed").textContent = removedId ? "Return to current page" : "View removed page " + lastEdit.pages[0];
  }
  $("actual").textContent = (zoom || 100) + "%";
  $("actual").setAttribute("aria-pressed", zoom === 100);
  $("fit").setAttribute("aria-pressed", zoom === 0);
  $("minus").disabled = zoom === 25;
  $("plus").disabled = zoom === 250;
  for (const [id, item] of mounts) {
    if (selected === id) item.button.setAttribute("aria-current", "page");
    else item.button.removeAttribute("aria-current");
  }
  if (scrollToPage && !$("pages").hidden) {
    mounts.get(selected)?.button.scrollIntoView({block: "nearest"});
  }
}

function message(kind, text) {
  $("status").dataset.kind = kind;
  $("status").textContent = text;
}

function report() {
  const failed = latest?.status === "failed";
  $("failure").hidden = !failed;
  if (failed) {
    message("failed", "Edit failed");
    const kept = state.revision ? "Revision " + state.revision + " kept" : "Draft has no pages yet";
    $("failure").textContent = kept + " · " + latest.code.replaceAll("_", " ").toLowerCase();
  } else {
    message("saved", state.revision ? "Saved" : "Ready");
  }
}

function availableWidth() {
  const padding = innerWidth <= 510 ? 20 : 40;
  const gap = innerWidth <= 510 ? 10 : 20;
  const available = canvas.clientWidth - padding;
  return Math.max(120, Math.floor(comparing ? (available - gap) / 2 : available));
}

async function paper(page, snapshot, width, label, signal) {
  const figure = make("figure");
  figure.style.width = width + "px";
  if (comparing) figure.append(make("figcaption", label));
  if (page) {
    const image = await picture(page, snapshot, width * Math.min(2, devicePixelRatio), label, signal);
    image.className = "paper";
    figure.append(image);
  } else {
    const change = removedId ? "removed" : "added";
    figure.append(make("div", "This page was " + change + " in the current revision.", "missing"));
  }
  return figure;
}

function onPaint(job, snapshot, revision) {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (job.signal.aborted) return;
    canvas.dataset.snapshot = snapshot;
    canvas.dataset.revision = revision;
    canvas.dataset.pageId = selected;
    canvas.dataset.paintedMs = Math.round(performance.timeOrigin + performance.now());
    canvas.setAttribute("aria-busy", "false");
    report();
  }));
}

async function draw(resetScroll = false) {
  const index = activeIndex();
  if (index < 0) return;
  const {snapshot, previous, revision, pages, older} = state;
  const page = pages[index];
  const prior = comparing ? older.find((item) => item.id === (removedId || selected)) : null;
  const fitWidth = availableWidth();
  const width = (item) => zoom && !comparing ? Math.round(item.w * zoom / 75) : fitWidth;
  const label = "Page " + (index + 1) + " of " + pages.length + ", revision " + revision;
  const key = [page.key, prior?.key, comparing ? revision : 0, width(page), devicePixelRatio].join("-");
  pending?.abort();
  const job = new AbortController();
  pending = job;
  if (painted === key && !restart) {
    const last = $("sheets").lastElementChild;
    if (last && !comparing) last.querySelector("img").alt = label;
    if (resetScroll) canvas.scrollTo(0, 0);
    onPaint(job, snapshot, revision);
    return;
  }
  canvas.setAttribute("aria-busy", "true");
  message("pending", "Updating");
  try {
    const next = [];
    if (comparing) {
      next.push(paper(prior, previous, fitWidth, "Previous · R" + (revision - 1), job.signal));
    }
    next.push(paper(removedId ? null : page, snapshot, width(page), comparing ? "Current · R" + revision : label, job.signal));
    const figures = await Promise.all(next);
    if (job.signal.aborted) return;
    const {scrollTop, scrollLeft} = canvas;
    $("sheets").replaceChildren(...figures);
    $("sheets").hidden = false;
    $("empty").hidden = true;
    canvas.scrollTo(resetScroll ? 0 : scrollLeft, resetScroll ? 0 : scrollTop);
    painted = key;
    restart = false;
    onPaint(job, snapshot, revision);
  } catch {
    if (job.signal.aborted) return;
    restart = true;
    message("failed", "Render failed");
    canvas.setAttribute("aria-busy", "false");
  }
}

function navigate(id) {
  if (!mounts.has(id)) return;
  if (removedId) comparing = false;
  removedId = "";
  const changed = selected !== id;
  selected = id;
  if (narrow.matches) closeRails();
  controls(true);
  $("announcement").textContent = "Page " + (activeIndex() + 1) + " of " + state.pages.length;
  draw(changed);
}

function go(index) {
  if (state?.pages[index]) navigate(state.pages[index].id);
}

function setRail(panel, open) {
  $(panel).hidden = !open;
  $(panel + "-toggle").setAttribute("aria-expanded", open);
  if (!open && panel === "pages") {
    for (const id of visible) cancelMini(id);
  }
}

function closeRails() {
  for (const panel of ["pages", "changes"]) {
    if (!$(panel).hidden) {
      setRail(panel, false);
      $(panel + "-toggle").focus();
    }
  }
}

function arrange() {
  setRail("pages", !narrow.matches);
  setRail("changes", !narrow.matches);
}

for (const panel of ["pages", "changes"]) {
  $(panel + "-toggle").onclick = () => {
    const open = $(panel).hidden;
    if (narrow.matches) closeRails();
    setRail(panel, open);
    if (narrow.matches && open) {
      $(panel).querySelector("button[aria-current],button:not(:disabled),input")?.focus();
    }
  };
}
arrange();
narrow.addEventListener("change", arrange);
new ResizeObserver(() => draw()).observe(canvas);
$("back").onclick = () => go(activeIndex() - 1);
$("forward").onclick = () => go(activeIndex() + 1);
$("number").onchange = () => {
  go(Number($("number").value) - 1);
  $("number").value = activeIndex() + 1;
};
$("number").onkeydown = (event) => {
  if (event.key === "Enter") $("number").blur();
};
$("jump").onclick = () => navigate(jumpTarget(lastEdit));
$("compare").onclick = () => {
  removedId = "";
  comparing = !comparing;
  if (narrow.matches) closeRails();
  controls();
  draw();
};
$("removed").onclick = () => {
  removedId = removedId ? "" : lastEdit.page_ids[0];
  comparing = Boolean(removedId);
  if (narrow.matches) closeRails();
  controls();
  draw();
};
for (const id of ["fit", "actual", "plus", "minus"]) {
  $(id).onclick = () => {
    removedId = "";
    if (comparing) comparing = false;
    const step = id === "plus" ? 25 : -25;
    zoom = id === "fit" ? 0 : id === "actual" ? 100 : Math.max(25, Math.min(250, (zoom || 100) + step));
    controls();
    draw();
  };
}

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && narrow.matches) closeRails();
  if (!state || event.target.matches("input") || event.altKey || event.ctrlKey || event.metaKey) return;
  const index = activeIndex();
  const keys = {
    PageDown: index + 1, ArrowRight: index + 1, PageUp: index - 1,
    ArrowLeft: index - 1, Home: 0, End: state.pages.length - 1
  };
  if (Object.hasOwn(keys, event.key)) {
    event.preventDefault();
    go(keys[event.key]);
  }
});

const names = {
  new_document: "Created", add_page: "Add page", delete_page: "Delete page",
  reorder_pages: "Reorder", set_page_layout: "Layout", add_text: "Add text",
  edit_text: "Edit text", place_image: "Place image", edit_image: "Edit image",
  clip_image: "Clip image", replace_image: "Replace image",
  add_shape: "Add shape", set_color: "Set color",
  set_background: "Set background",
  set_gradient: "Set gradient",
  set_header: "Set header",
  set_footer: "Set footer",
  set_page_numbers: "Page numbers",
  set_watermark: "Set watermark",
  export_document: "Export"
};

function addHistory(event) {
  const row = make("li");
  const button = make("button");
  const title = names[event.operation] || event.operation.replaceAll("_", " ");
  const affected = event.pages.length ? "p. " + event.pages.join(", ") : "All";
  const short = event.pages.length > 2 ? event.pages.length + " pp." : affected;
  const result = {saved: "Saved", exported: "Exported", failed: "Failed"}[event.status];
  const full = [title, affected, result, "revision " + event.revision, event.code].filter(Boolean).join(", ");
  button.title = full;
  button.setAttribute("aria-label", full);
  button.append(
    make("span", "R" + event.revision, "rev"), make("span", title),
    make("span", short, "affected"), make("span", result, event.code ? "failed" : "result")
  );
  button.dataset.targets = event.page_ids.join(" ");
  button.onclick = () => navigate(jumpTarget(event));
  row.append(button);
  $("history").append(row);
}

function update(next) {
  const before = activeIndex();
  const oldId = selected;
  if (removedId && state?.revision !== next.revision) {
    removedId = "";
    comparing = false;
  }
  state = next;
  if (state.render_cache) {
    canvas.dataset.serverPeakBytes = state.render_cache.peak_bytes;
    canvas.dataset.serverPeakEntries = state.render_cache.peak_images;
  }
  const list = $("history");
  const wasAtEnd = list.scrollTop + list.clientHeight >= list.scrollHeight - 8;
  for (const event of state.events) {
    latest = event;
    if (event.status === "saved") lastEdit = event;
    addHistory(event);
  }
  if (wasAtEnd) list.scrollTop = list.scrollHeight;
  $("name").textContent = state.title;
  $("name").title = state.title;
  document.title = state.title + " · AgentPDF";
  $("revision").textContent = state.revision ? "R" + state.revision : "";
  $("history-count").textContent = state.number || "";
  $("empty-title").textContent = "Waiting for the first page";
  $("hint").textContent = "Ask your MCP client to create a document in the “" + state.build + "” draft.";
  updateRail();
  for (const button of list.querySelectorAll("button")) {
    button.disabled = !button.dataset.targets.split(" ").some((id) => mounts.has(id));
  }
  if (activeIndex() === -1) {
    selected = state.pages[Math.max(0, Math.min(before, state.pages.length - 1))]?.id || "";
  }
  if ($("follow").checked && latest?.status === "saved") selected = jumpTarget(lastEdit) || selected;
  controls(oldId !== selected);
  if (latest) $("announcement").textContent = list.lastElementChild.firstElementChild.title;
  if (state.pages.length) draw(oldId !== selected);
  else report();
}

let delay = 180;
async function poll() {
  try {
    const response = await request("/state/" + (state?.number ?? -1), AbortSignal.timeout(5000));
    if (response.status === 401) {
      message("failed", "Access required");
      $("empty-title").textContent = "Open the private preview link";
      $("hint").textContent = "Start a new preview from your AgentPDF terminal.";
      return;
    }
    if (!response.ok) throw new Error("Disconnected");
    if (response.status !== 204) update(await response.json());
    else if (restart) draw();
    else if (delay > 180) report();
    delay = 180;
  } catch {
    message("connecting", "Reconnecting");
    delay = Math.min(3000, delay * 2);
  }
  setTimeout(poll, document.hidden ? Math.max(650, delay) : delay);
}
poll();
