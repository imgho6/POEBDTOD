import { waitUntil } from "@vercel/functions";

export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");
  const host = process.env.VERCEL_URL;
  if (!host) return res.status(500).json({ ok: false, error: "VERCEL_URL is unavailable" });
  const workerUrl = `https://${host}/api/telegram-cron-worker`;

  if (req.method === "GET") {
    try {
      const response = await fetch(workerUrl);
      const body = await response.text();
      res.status(response.status);
      res.setHeader("Content-Type", response.headers.get("content-type") || "application/json");
      return res.send(body);
    } catch (error) {
      return res.status(502).json({ ok: false, error: "Could not read scheduler heartbeat" });
    }
  }

  if (req.method !== "POST") {
    res.setHeader("Allow", "GET, POST");
    return res.status(405).json({ ok: false, error: "method_not_allowed" });
  }

  const secret = process.env.CRON_SECRET || "";
  if (!secret || (req.headers.authorization || "") !== `Bearer ${secret}`) {
    return res.status(401).json({ ok: false, error: "Unauthorized" });
  }

  const task = fetch(workerUrl, {
    method: "POST",
    headers: { Authorization: `Bearer ${secret}` },
    signal: AbortSignal.timeout(65_000),
  }).then(async (response) => {
    const body = await response.text();
    if (!response.ok) console.error("Telegram scheduler worker failed", response.status, body.slice(0, 2000));
    else console.log("Telegram scheduler worker completed", response.status, body.slice(0, 2000));
  }).catch((error) => console.error("Telegram scheduler worker request failed", error));

  waitUntil(task);
  return res.status(202).json({
    ok: true,
    accepted: true,
    message: "Scheduler cycle accepted; check the Neon heartbeat for completion.",
  });
}
