// Records a walkthrough of the RAGuard page (headless Chrome over the DevTools protocol, no extra packages).
// Frames go to OUT/frames; OUT/frames.txt is an ffmpeg concat list with each frame's on-screen duration.
import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";

const OUT = process.argv[2], DOCS = process.argv[3], URL = "http://127.0.0.1:8766/";
const W = 1280, H = 720;
mkdirSync(OUT + "/frames", { recursive: true });
const chrome = spawn("google-chrome", ["--headless=new", "--remote-debugging-port=9334", "--no-first-run",
  "--user-data-dir=" + OUT + "/profile", `--window-size=${W},${H}`, "--hide-scrollbars", "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws, id = 0; const pending = new Map();
for (let i = 0; i < 50; i++) { try { const t = await (await fetch("http://127.0.0.1:9334/json")).json(); const p = t.find((x) => x.type === "page"); if (p) { ws = new WebSocket(p.webSocketDebuggerUrl); break; } } catch {} await sleep(200); }
await new Promise((r) => ws.onopen = r);
ws.onmessage = (m) => { const d = JSON.parse(m.data); if (pending.has(d.id)) { pending.get(d.id)(d); pending.delete(d.id); } };
const send = (method, params = {}) => new Promise((r) => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const js = async (expr) => (await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true })).result?.result?.value;
await send("Page.enable"); await send("Runtime.enable"); await send("DOM.enable");
await send("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 1, mobile: false });

// ---------- recorder ----------
const frames = []; let recording = false, speed = 1, gap = 0;
async function recorder() {
  while (recording) {
    const t = Date.now();
    const r = await send("Page.captureScreenshot", { format: "jpeg", quality: 85 });
    if (r.result) {
      const f = `${OUT}/frames/${String(frames.length).padStart(5, "0")}.jpg`;
      writeFileSync(f, Buffer.from(r.result.data, "base64"));
      frames.push({ f, t, speed });
    }
    const wait = gap - (Date.now() - t);
    if (wait > 0) await sleep(wait);
  }
}
const realtime = () => { speed = 1; gap = 0; };
const fastforward = (factor) => { speed = factor; gap = 1500; };

// ---------- overlay: cursor, captions, title cards ----------
const OVERLAY = `(() => {
  if (document.getElementById("demo-cursor")) return;
  const st = document.createElement("style");
  st.textContent = \`
    #demo-cursor { position: fixed; z-index: 99999; left: 640px; top: 400px; width: 26px; height: 26px; pointer-events: none;
      transition: left .7s cubic-bezier(.4,0,.2,1), top .7s cubic-bezier(.4,0,.2,1); filter: drop-shadow(0 2px 3px rgba(0,0,0,.35)); }
    #demo-cursor.click::after { content: ""; position: absolute; left: -10px; top: -10px; width: 26px; height: 26px; border-radius: 50%;
      border: 3px solid #EFAF22; animation: demo-ring .45s ease-out; }
    @keyframes demo-ring { from { transform: scale(.4); opacity: 1; } to { transform: scale(1.6); opacity: 0; } }
    #demo-cap { position: fixed; z-index: 99998; left: 50%; bottom: 22px; transform: translateX(-50%); max-width: 1040px;
      background: rgba(21,23,25,.88); color: #fff; font: 500 19px/1.4 "Poppins", system-ui, sans-serif; padding: 12px 22px;
      border-radius: 14px; box-shadow: 0 8px 28px rgba(0,0,0,.25); display: flex; gap: 12px; align-items: center; transition: opacity .3s; }
    #demo-cap .k { flex: none; background: #EFAF22; color: #151719; font: 700 16px "Fredoka", system-ui, sans-serif; border-radius: 9px;
      padding: 2px 10px; }
    #demo-cap.off { opacity: 0; }
    #demo-card { position: fixed; inset: 0; z-index: 100000; display: grid; place-items: center; text-align: center; color: #fff;
      background: linear-gradient(135deg, #3860C1 0%, #2C4FA6 100%); transition: opacity .5s; }
    #demo-card.off { opacity: 0; pointer-events: none; }
    #demo-card .box { max-width: 900px; padding: 0 40px; }
    #demo-card img { height: 54px; background: #fff; border-radius: 14px; padding: 10px 16px; margin-bottom: 26px; }
    #demo-card h1 { font: 700 54px/1.15 "Fredoka", system-ui, sans-serif; margin: 0 0 14px; }
    #demo-card p { font: 400 22px/1.5 "Poppins", system-ui, sans-serif; margin: 0; color: rgba(255,255,255,.9); }
    #demo-card .tag { display: inline-block; margin-top: 22px; background: rgba(255,255,255,.16); border-radius: 999px;
      padding: 6px 16px; font: 500 16px "Poppins", system-ui, sans-serif; }\`;
  document.head.append(st);
  const c = document.createElement("div"); c.id = "demo-cursor";
  c.innerHTML = '<svg viewBox="0 0 24 24" width="26" height="26"><path d="M4 2l16 10.5-7 1.6-3.6 6.9z" fill="#fff" stroke="#151719" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  const cap = document.createElement("div"); cap.id = "demo-cap"; cap.className = "off";
  const card = document.createElement("div"); card.id = "demo-card"; card.className = "off";
  document.body.append(c, cap, card);
})()`;
const caption = async (text, key = "") => js(`(() => { const c = document.getElementById("demo-cap");
  c.innerHTML = ${JSON.stringify(key)} ? '<span class="k">' + ${JSON.stringify(key)} + '</span>' : ""; c.append(document.createTextNode(${JSON.stringify(text)}));
  c.classList.toggle("off", !${JSON.stringify(text)}); })()`);
const card = async (title, sub, tag) => js(`(() => { const d = document.getElementById("demo-card");
  d.innerHTML = '<div class="box"><img src="/static/img/taleemabad-wordmark.png"><h1></h1><p></p>' + (${JSON.stringify(tag || "")} ? '<div class="tag"></div>' : '') + '</div>';
  d.querySelector("h1").textContent = ${JSON.stringify(title)}; d.querySelector("p").textContent = ${JSON.stringify(sub)};
  if (d.querySelector(".tag")) d.querySelector(".tag").textContent = ${JSON.stringify(tag || "")};
  d.classList.remove("off"); })()`);
const hideCard = async () => js(`document.getElementById("demo-card").classList.add("off")`);
const center = async (sel) => js(`(() => { const e = ${sel}; if (!e) return null; e.scrollIntoView({ block: "center", behavior: "instant" });
  const r = e.getBoundingClientRect(); return [r.left + Math.min(r.width / 2, 60), r.top + r.height / 2]; })()`);
async function moveTo(sel) {
  const p = await center(sel);
  if (!p) throw new Error("not found: " + sel);
  await js(`Object.assign(document.getElementById("demo-cursor").style, { left: "${p[0]}px", top: "${p[1]}px" })`);
  await sleep(850);
}
async function click(sel) {
  await moveTo(sel);
  await js(`(() => { const c = document.getElementById("demo-cursor"); c.classList.remove("click"); void c.offsetWidth; c.classList.add("click"); })()`);
  await js(`(${sel}).click()`);
  await sleep(500);
}
async function type(sel, text) {
  await click(sel);
  await js(`(${sel}).value = ""`);
  for (const ch of text) { await js(`(${sel}).value += ${JSON.stringify(ch)}`); await sleep(38); }
}
async function scrollTo(sel, block = "start") {
  await js(`(${sel}).scrollIntoView({ block: "${block}", behavior: "smooth" })`); await sleep(1200);
}
const byText = (tag, text) => `[...document.querySelectorAll(${JSON.stringify(tag)})].find(e => e.textContent.trim() === ${JSON.stringify(text)})`;
const rowOf = (title) => `[...document.querySelectorAll("#lib tbody tr")].find(r => r.querySelector(".t")?.textContent === ${JSON.stringify(title)})`;

// ================= the walkthrough =================
await send("Page.navigate", { url: URL + "#documents" }); await sleep(3000);
await js(OVERLAY); await js(`document.fonts.ready`);
await card("RAGuard", "A guard layer for RAG: check your documents before you trust the answer.", "R&D prototype · built on Ask the Workspace's search");
recording = true; const rec = recorder();
await sleep(4200);
await hideCard(); await sleep(800);

// 1. Add documents once
await caption("Add your documents once: PDF, Word, Excel, PowerPoint or text.", "1");
await sleep(2600);
await moveTo(`document.getElementById("drop")`);
const { root } = (await send("DOM.getDocument", {})).result;
const { nodeId } = (await send("DOM.querySelector", { nodeId: root.nodeId, selector: "#files" })).result;
const names = ["Leave-Policy-2023.pdf", "Leave-Policy-2025.docx", "Leave-FAQ.md", "Staff-Handbook-Extract.docx", "Sick-Leave-Memo-2022.pdf"];
await send("DOM.setFileInputFiles", { nodeId, files: names.map((n) => DOCS + "/" + n) });
await caption("Each file is read and made searchable once, then kept on this computer.", "1");
for (let i = 0; i < 60; i++) {
  const st = await js(`[...document.querySelectorAll("#lib .st-chip")].map(c => c.textContent)`);
  if (st && st.length === 5 && st.every((x) => x.startsWith("Ready"))) break;
  await sleep(500);
}
await sleep(2200);

// dates and "replaces"
await caption("Say when each was issued and what it replaces: the newer one wins when two disagree.", "1");
const dates = { "Leave Policy 2023": "2023-01-15", "Leave Policy 2025": "2025-03-01", "Leave FAQ": "2025-06-10",
  "Staff Handbook Extract": "2025-06-10", "Sick Leave Memo 2022": "2022-05-02" };
for (const [title, d] of Object.entries(dates)) {
  const sel = `${rowOf(title)}.querySelector("input[type=date]")`;
  await moveTo(sel);
  await js(`(() => { const e = ${sel}; e.value = "${d}"; e.dispatchEvent(new Event("change")); })()`);
  await sleep(700);
}
const tick = async (title, other) => {
  await click(`${rowOf(title)}.querySelector("summary")`);
  await click(`[...${rowOf(title)}.querySelectorAll("details label")].find(l => l.textContent === ${JSON.stringify(other)}).querySelector("input")`);
  await sleep(900);
};
await tick("Leave Policy 2025", "Leave Policy 2023");
await tick("Sick Leave Memo 2022", "Leave Policy 2025");
await sleep(1800);

// 2. Ask
await click(`document.querySelector('a.hbtn[data-view="ask"]')`);
await caption("Then ask any factual question. Nothing to attach: the library is ready.", "2");
await sleep(1500);
await type(`document.getElementById("question")`, "How many days of annual leave does a full-time employee get?");
await sleep(900);
await moveTo(`document.getElementById("pick")`);
await caption("All five documents are compared with each other. Untick any to leave it out.", "2");
await sleep(3000);
await moveTo(`document.querySelector('input[name=backend][value=local]').closest("label")`);
await caption("The reasoning runs on our own server (Spark). Nothing goes to an outside company.", "2");
await sleep(3800);
await click(`document.getElementById("run")`);

// checking (sped up)
await caption("It pulls out every claim and checks it against the other documents. (About 3 minutes, sped up.)", "3");
fastforward(0.05);
let asked = false;
for (let i = 0; i < 600; i++) {
  const st = await js(`[!document.getElementById("ask").classList.contains("hidden"), !document.getElementById("result").classList.contains("hidden"), document.getElementById("runErr").textContent]`);
  if (st[2]) { console.log("ERROR", st[2]); break; }
  if (st[0] && !asked) {
    realtime();
    await caption("When documents disagree about which one is current, it asks you.", "3");
    await sleep(4500);
    await click(byText("#askChoices button", "Leave Policy 2025"));
    asked = true;
    await caption("Checking claims with your answer… (sped up)", "3");
    fastforward(0.05);
  }
  if (st[1]) break;
  await sleep(1000);
}
realtime();

// 4. Report
await sleep(1000);
await caption("The answer comes first, with what you should know about it.", "4");
await moveTo(`document.querySelector("#answer .text")`);
await sleep(4500);
await scrollTo(`document.querySelector("#claims").closest(".card")`);
await caption("Every claim is labelled: verified, single source, outdated, contradicted, or no evidence.", "4");
await moveTo(`document.querySelector("#chips .lab")`);
await sleep(3500);
await click(`document.querySelector("#chips .lab.outdated")`);
await caption("Filter by label. The 2023 figure is outdated: the 2025 policy replaced it.", "4");
await sleep(2500);
await click(`document.querySelector("#claims .src details summary")`);
await caption("Open any claim to see the exact passages behind it.", "4");
await sleep(3800);
await click(`document.querySelector("#chips .lab.outdated")`);
await scrollTo(`document.querySelector("#contra")`);
await caption("Contradictions are shown side by side, so you can see who says what.", "4");
await sleep(4500);

// 5. Past checks
await click(`document.querySelector('a.hbtn[data-view="history"]')`);
await caption("Every check is saved. Open any of them again later.", "5");
await sleep(3500);
await caption("");
await card("RAGuard", "Add documents once. Ask anything. Know what to trust.", "Private: runs on our own server · PDF, Word, Excel, PowerPoint · github.com/Nimra26/claim-verifier");
await sleep(5000);

recording = false; await rec;
// durations: real gap to the next frame, times that frame's speed
const lines = [];
for (let i = 0; i < frames.length; i++) {
  const next = frames[i + 1] ? frames[i + 1].t : frames[i].t + 200;
  const dur = Math.max(0.04, ((next - frames[i].t) / 1000) * frames[i].speed);
  lines.push(`file '${frames[i].f}'`, `duration ${dur.toFixed(3)}`);
}
lines.push(`file '${frames[frames.length - 1].f}'`);
writeFileSync(OUT + "/frames.txt", lines.join("\n") + "\n");
console.log("frames:", frames.length, "video seconds:", lines.filter((l) => l.startsWith("duration")).reduce((a, l) => a + parseFloat(l.split(" ")[1]), 0).toFixed(1));
ws.close(); chrome.kill();
