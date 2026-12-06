export type Mode = "manual" | "assist" | "auto";

export interface RunPayload {
  mode: Mode;
  sweep_args: string;
  rank_args: string;
  wf_splits?: number;
  wf_min_trades?: number;
  champion_json?: string;
}

const api = {
  async run(payload: RunPayload) {
    const r = await fetch("/api/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  },
  async cancel() {
    const r = await fetch("/api/cancel", { method: "POST" });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  },
  async status() {
    const r = await fetch("/api/status");
    return r.json();
  },
  async champion() {
    const r = await fetch("/api/champion");
    return r.json();
  },
};

export default api;
