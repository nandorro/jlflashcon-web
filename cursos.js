/* Ventana Cursos de jlflashcon web: busca series (cursos) de YouTube, de la mas moderna a la mas antigua,
   y deja abrirlas, descargar toda la serie o solo los videos marcados. Necesita el servidor de jlflashcon. */
(() => {
"use strict";
const $ = (id) => document.getElementById(id);
const J = () => window.__jl;
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const mins = (s) => (s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor(s % 3600 / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`
  : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`);
const norm = (s) => (s || "").normalize("NFD").replace(/\p{M}+/gu, "").toLowerCase();
const S = { series: [], serie: null, videos: [], checked: new Set(), view: "list" };
const msg = (t) => { $("cur-msg").textContent = t || ""; };

function server() { return J() && J().st.server; }
function show(view) {
  S.view = view;
  $("cur-detail").hidden = view !== "detail";
  $("cur-list").hidden = view !== "list";
  $("cur-form").hidden = $("cursos").querySelector(".cur-opts").hidden = view !== "list";
  $("cur-title").textContent = view === "detail" ? "📚 Serie" : "🎓 Cursos";
}
function open() {
  $("cursos").hidden = false; show(S.series.length ? "list" : "list");
  document.body.style.overflow = "hidden";
  $("cur-q").focus();
  if (!server()) msg("Para buscar cursos necesitas el servidor de jlflashcon (botón ⚙ de la página principal).");
}
function close() { $("cursos").hidden = true; document.body.style.overflow = ""; }
function back() { if (S.view === "detail") { show("list"); msg(`${S.series.length} series.`); } else close(); }

function orden(series, o) {
  const f = (s) => s.date || "";
  const con = series.filter((s) => s.date), sin = series.filter((s) => !s.date);
  if (o === "antiguo") return [...con.sort((a, b) => f(a).localeCompare(f(b))), ...sin];
  if (o === "videos") return [...series].sort((a, b) => b.count - a.count);
  if (o === "az") return [...series].sort((a, b) => norm(a.title).localeCompare(norm(b.title)));
  return [...con.sort((a, b) => f(b).localeCompare(f(a))), ...sin];
}

async function buscar(ev) {
  ev && ev.preventDefault();
  const q = $("cur-q").value.trim();
  if (!q) { msg("Escribe el tipo de curso que quieres (por ejemplo: python)."); return; }
  if (!server()) { msg("Para buscar cursos necesitas el servidor de jlflashcon en tu PC (botón ⚙)."); return; }
  $("cur-go").disabled = true; $("cur-list").innerHTML = "";
  msg(`Buscando cursos de «${q}»… (unos segundos)`);
  try {
    const p = new URLSearchParams({ q, orden: $("cur-orden").value, min: $("cur-min").value, n: $("cur-n").value });
    S.series = (await J().fetchJson(`${server()}/api/cursos?${p}`, 180000)).series;
    pintarSeries();
  } catch (e) { msg("No pude buscar: " + J().friendlyError(e.message)); }
  $("cur-go").disabled = false;
}

function pintarSeries() {
  const box = $("cur-list"); box.innerHTML = "";
  if (!S.series.length) { msg("No he encontrado series con tantos vídeos. Prueba otro tema o baja el mínimo."); return; }
  const nombres = { reciente: "más reciente primero", antiguo: "más antiguo primero", videos: "más vídeos primero", az: "A-Z" };
  msg(`${S.series.length} series, ${nombres[$("cur-orden").value]}. Fecha = última actualización de la serie.`);
  for (const s of S.series) {
    const c = document.createElement("div"); c.className = "cur-card";
    c.innerHTML = `<div class="tx"><b>${esc(s.title)}</b><small>${esc(s.channel)} · ${s.count} vídeos · ${s.date ? "actualizada " + s.date : "sin fecha"}</small></div><div class="bt"></div>`;
    const bt = c.querySelector(".bt");
    const mk = (t, fn) => { const b = document.createElement("button"); b.type = "button"; b.textContent = t; b.onclick = fn; bt.append(b); };
    mk("📂 Abrir", () => abrir(s));
    mk("⬇ Serie MP4", () => abrir(s, () => bajar("mp4", false)));
    mk("⬇ Serie MP3", () => abrir(s, () => bajar("mp3", false)));
    mk("🔗 Enlace", () => { navigator.clipboard && navigator.clipboard.writeText(s.url); msg("Enlace copiado: " + s.url); });
    box.append(c);
  }
}

async function abrir(s, luego) {
  S.serie = s; msg(`Cargando «${s.title}»…`);
  try {
    const r = await J().fetchJson(`${server()}/api/serie?id=${encodeURIComponent(s.id)}`, 120000);
    S.videos = r.videos; S.checked = new Set(r.videos.map((v) => v.id));
    const total = r.videos.reduce((a, v) => a + v.dur, 0);
    $("cur-head").innerHTML = `<b>${esc(s.title)}</b><br><span class="muted">${esc(s.channel)} · ${r.videos.length} vídeos · ${mins(total)} en total${s.date ? " · actualizada " + s.date : ""}</span>`;
    $("cur-ab").value = 1; $("cur-bis").value = r.videos.length; $("cur-filter").value = ""; $("cur-inv").checked = false;
    show("detail"); pintarVideos();
    msg("Marca los vídeos que quieras o usa «Toda la serie». Toca el título para verlo.");
    if (luego) luego();
  } catch (e) { msg("No pude cargar la serie: " + J().friendlyError(e.message)); }
}

function pintarVideos() {
  const ul = $("cur-videos"); ul.innerHTML = "";
  const q = norm($("cur-filter").value);
  let filas = S.videos.map((v, i) => ({ v, n: i + 1 })).filter((x) => norm(x.v.title).includes(q));
  if ($("cur-inv").checked) filas.reverse();
  for (const { v, n } of filas) {
    const li = document.createElement("li");
    li.innerHTML = `<input type="checkbox" ${S.checked.has(v.id) ? "checked" : ""}><span class="n">${String(n).padStart(2, "0")}</span><span class="t">${esc(v.title)}</span><span class="d">${mins(v.dur)}</span>`;
    li.querySelector("input").onchange = (e) => { e.target.checked ? S.checked.add(v.id) : S.checked.delete(v.id); };
    li.querySelector(".t").onclick = () => { close(); J().play(v.id); };
    ul.append(li);
  }
}

function marcar(fn) {
  S.videos.forEach((v, i) => { fn(v, i + 1) ? S.checked.add(v.id) : S.checked.delete(v.id); });
  pintarVideos();
}

function bajar(kind, soloMarcados) {
  const lista = S.videos.map((v, i) => ({ v, n: i + 1 })).filter((x) => !soloMarcados || S.checked.has(x.v.id));
  if (!lista.length) { msg("No hay vídeos marcados."); return; }
  const ancho = Math.max(2, String(S.videos.length).length);
  const pref = $("cur-num").checked ? lista.map((x) => String(x.n).padStart(ancho, "0") + " - ") : null;
  msg(`Descargando ${lista.length} vídeo(s) en ${kind.toUpperCase()}… (el progreso se ve en la página principal)`);
  close();
  J().download(lista.map((x) => x.v.id), kind, undefined, pref);
}

$("b-cursos").onclick = open;
$("cur-back").onclick = back;
$("cur-form").onsubmit = buscar;
$("cur-orden").onchange = () => { if (S.series.length) { S.series = orden(S.series, $("cur-orden").value); pintarSeries(); } };
$("cur-filter").oninput = pintarVideos;
$("cur-inv").onchange = pintarVideos;
$("cur-all").onclick = () => marcar(() => true);
$("cur-none").onclick = () => marcar(() => false);
$("cur-flip").onclick = () => marcar((v) => !S.checked.has(v.id));
$("cur-range").onclick = () => {
  const a = Math.min(+$("cur-ab").value, +$("cur-bis").value), b = Math.max(+$("cur-ab").value, +$("cur-bis").value);
  marcar((v, n) => n >= a && n <= b);
};
$("cur-sel-mp4").onclick = () => bajar("mp4", true);
$("cur-sel-mp3").onclick = () => bajar("mp3", true);
$("cur-ser-mp4").onclick = () => bajar("mp4", false);
$("cur-ser-mp3").onclick = () => bajar("mp3", false);
addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("cursos").hidden) back(); });
})();
