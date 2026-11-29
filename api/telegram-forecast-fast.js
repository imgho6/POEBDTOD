import { waitUntil } from "@vercel/functions";

export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");
  if (req.method !== "POST") {
    res.setHeader("Allow", "POST");
    return res.status(405).json({ ok: false, error: "method_not_allowed" });
  }

  const secret = process.env.CRON_SECRET || "";
  if (!secret || (req.headers.authorization || "") !== `Bearer ${secret}`) {
    return res.status(401).json({ ok: false, error: "Unauthorized" });
  }

  const host = process.env.VERCEL_URL;
  if (!host) return res.status(500).json({ ok: false, error: "VERCEL_URL is unavailable" });
  const workerUrl = `https://${host}/api/telegram-cron-worker`;

  const task = fetch(workerUrl, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${secret}`,
      "X-Scheduler-Mode": "forecast",
    },
    signal: AbortSignal.timeout(25_000),
  }).then(async (response) => {
    const body = await response.text();
    if (!response.ok) console.error("Fast Telegram forecast failed", response.status, body.slice(0, 2000));
    else console.log("Fast Telegram forecast completed", response.status, body.slice(0, 2000));
  }).catch((error) => console.error("Fast Telegram forecast request failed", error));

  waitUntil(task);
  return res.status(202).json({
    ok: true,
    accepted: true,
    message: "Fast cached forecast accepted.",
  });
}
