"""A small dashboard: see every phone, add jobs, watch each step, approve or stop."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from .farm import Farm

MEDIA = {".png": "image/png", ".svg": "image/svg+xml"}


class NewJob(BaseModel):
    task: str = Field(min_length=3, max_length=500)
    copies: int = Field(default=1, ge=1, le=20)
    device: str | None = Field(default=None, max_length=100)


def create_app(farm: Farm) -> FastAPI:
    app = FastAPI(title="phone-agent")
    runs = Path(farm.runs_dir).resolve()

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return PAGE

    @app.get("/api/state")
    def state() -> dict:
        return farm.snapshot()

    @app.post("/api/jobs")
    def add_job(body: NewJob) -> dict:
        if body.device and body.device not in farm.devices:
            raise HTTPException(404, "no such phone")
        jobs = [farm.submit(body.task, body.device or None) for _ in range(body.copies)]
        return {"jobs": [job.id for job in jobs]}

    @app.post("/api/devices/{serial}/stop")
    def stop(serial: str) -> dict:
        if serial not in farm.devices:
            raise HTTPException(404, "no such phone")
        farm.stop_device(serial)
        return {"stopped": serial}

    @app.post("/api/jobs/{job_id}/{answer}")
    def decide(job_id: str, answer: str) -> dict:
        if answer not in ("approve", "deny"):
            raise HTTPException(404, "use approve or deny")
        if not farm.decide(job_id, answer == "approve"):
            raise HTTPException(409, "this job is not waiting for an approval")
        return {"job": job_id, "approved": answer == "approve"}

    @app.get("/runs/{job_id}/{name}")
    def picture(job_id: str, name: str) -> FileResponse:
        path = (runs / job_id / name).resolve()
        if runs not in path.parents or path.suffix not in MEDIA or not path.is_file():
            raise HTTPException(404, "not found")
        return FileResponse(path, media_type=MEDIA[path.suffix])

    return app


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>phone-agent</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root { color-scheme: light dark; --line:#d1d5db; --muted:#6b7280; --ok:#16a34a; --bad:#dc2626; --warn:#d97706; }
  body { font: 15px/1.45 system-ui, sans-serif; margin: 0; padding: 20px 28px; }
  h1 { font-size: 20px; margin: 0 0 4px; } h2 { font-size: 15px; margin: 22px 0 8px; }
  .muted { color: var(--muted); } .row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
  input[type=text] { flex: 1; min-width: 280px; padding: 8px 10px; border: 1px solid var(--line); border-radius: 8px; font: inherit; }
  select { padding: 8px; border: 1px solid var(--line); border-radius: 8px; font: inherit; background: transparent; color: inherit; }
  input[type=number] { width: 64px; padding: 8px; border: 1px solid var(--line); border-radius: 8px; font: inherit; }
  button { padding: 8px 14px; border: 1px solid var(--line); border-radius: 8px; background: transparent; font: inherit; cursor: pointer; }
  button.primary { background: #2563eb; border-color: #2563eb; color: #fff; }
  .phones { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 14px; }
  .card { border: 1px solid var(--line); border-radius: 12px; padding: 12px; }
  .card img { width: 100%; aspect-ratio: 9/20; object-fit: contain; border-radius: 8px; background: #0001; margin-top: 8px; }
  .tag { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 12px; border: 1px solid var(--line); }
  .done { color: var(--ok); border-color: var(--ok); } .failed, .stuck, .max_steps { color: var(--bad); border-color: var(--bad); }
  .waiting_approval, .stopped { color: var(--warn); border-color: var(--warn); }
  table { border-collapse: collapse; width: 100%; } td, th { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }
  td:first-child code { white-space: nowrap; }
  ol { margin: 6px 0 0; padding-left: 20px; } li { margin: 2px 0; } code { font-size: 13px; }
  .approve { border: 1px solid var(--warn); border-radius: 8px; padding: 8px; margin-top: 8px; }
</style></head><body>
<h1>phone-agent</h1>
<div class="muted">One worker per phone. Each step is logged with a screenshot. Risky taps wait for a person.</div>
<h2>New job</h2>
<form class="row" id="form">
  <input type="text" id="task" placeholder="Example: open Notes and add a note titled Groceries with body Milk and eggs" required>
  <select id="device" aria-label="Which phone"><option value="">Any free phone</option></select>
  <label class="muted">copies <input type="number" id="copies" value="1" min="1" max="20"></label>
  <button class="primary">Add to queue</button>
</form>
<h2>Phones <span class="muted" id="queued"></span></h2>
<div class="phones" id="phones"></div>
<h2>Jobs</h2>
<table><thead><tr><th>Job</th><th>Task and steps</th><th>Phone</th><th>Status</th><th>Tokens</th></tr></thead>
<tbody id="jobs"></tbody></table>
<script>
const $ = id => document.getElementById(id);
const [task, copies, device, queued, phones, jobs] = ["task", "copies", "device", "queued", "phones", "jobs"].map($);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const post = (url, body) => fetch(url, {method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify(body || {})});
$("form").addEventListener("submit", async e => {
  e.preventDefault();
  const body = {task: task.value, copies: Number(copies.value) || 1, device: device.value || null};
  task.value = "";  // clear at once, so text typed while the request runs is not wiped
  await post("/api/jobs", body); refresh();
});
document.addEventListener("click", async e => {
  const b = e.target.closest("button[data-url]"); if (!b) return;
  await post(b.dataset.url); refresh();
});
async function refresh() {
  const s = await (await fetch("/api/state")).json();
  const byId = Object.fromEntries(s.jobs.map(j => [j.id, j]));
  if (device.options.length !== s.devices.length + 1) {
    const chosen = device.value;
    device.innerHTML = '<option value="">Any free phone</option>' + s.devices.map(d => `<option value="${esc(d.serial)}">Only ${esc(d.name)}</option>`).join("");
    device.value = chosen;
  }
  queued.textContent = s.queued ? `(${s.queued} waiting in the queue)` : "";
  phones.innerHTML = s.devices.map(d => {
    const j = byId[d.job];
    return `<div class="card"><div class="row"><b>${esc(d.name)}</b><span class="tag">${esc(d.kind)}</span>
      <span class="tag ${d.status === "busy" ? "waiting_approval" : ""}">${esc(d.status)}</span></div>
      <div class="muted">${j ? esc(j.id) + ": " + esc(j.task) : "no job"}${d.errors ? " · device errors: " + d.errors : ""}</div>
      ${d.screenshot ? `<img src="/runs/${esc(d.screenshot)}" alt="screen of ${esc(d.name)}">` : ""}
      ${j && j.pending ? `<div class="approve">Waiting for you. The agent wants to: <code>${esc(j.pending.action)}</code><div class="row" style="margin-top:6px">
        <button class="primary" data-url="/api/jobs/${esc(j.id)}/approve">Approve</button><button data-url="/api/jobs/${esc(j.id)}/deny">Deny</button></div></div>` : ""}
      ${d.status === "busy" ? `<div style="margin-top:8px"><button data-url="/api/devices/${encodeURIComponent(d.serial)}/stop">Stop this phone</button></div>` : ""}
    </div>`; }).join("");
  jobs.innerHTML = s.jobs.map(j => `<tr><td><code>${esc(j.id)}</code></td>
    <td>${esc(j.task)}${j.summary ? `<div class="muted">${esc(j.summary)}</div>` : ""}
      <ol>${j.steps.map(x => `<li value="${x.number}"><code>${esc(x.action)}</code> → ${esc(x.outcome)}${x.detail ? ": " + esc(x.detail) : ""}</li>`).join("")}</ol></td>
    <td>${esc(j.device_name)}${j.attempts > 1 ? `<div class="muted">attempt ${j.attempts}</div>` : ""}</td>
    <td><span class="tag ${esc(j.status)}">${esc(j.status.replace("_", " "))}</span></td>
    <td class="muted">${j.input_tokens} in<br>${j.output_tokens} out</td></tr>`).join("");
}
refresh(); setInterval(refresh, 1000);
</script></body></html>
"""
