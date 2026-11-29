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

  const startWorker = (mode, timeoutMs) => fetch(workerUrl, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${secret}`,
      "X-Scheduler-Mode": mode,
    },
    signal: AbortSignal.timeout(timeoutMs),
  }).then(async (response) => {
    const body = await response.text();
    const label = mode === "forecast" ? "Telegram fast forecast worker" : "Telegram scheduler worker";
    if (!response.ok) console.error(label + " failed", response.status, body.slice(0, 2000));
    else console.log(label + " completed", response.status, body.slice(0, 2000));
  }).catch((error) => {
    const label = mode === "forecast" ? "Telegram fast forecast worker" : "Telegram scheduler worker";
    console.error(label + " request failed", error);
  });

  // Trigger the cached forecast just before each half-hour boundary. The
  // worker waits for :00/:30; the boundary minute is a fallback in case the
  // pre-trigger was delayed or missed. All times are evaluated in Kyiv.
  const kyivMinute = Number(
    new Intl.DateTimeFormat("en-GB", {
      timeZone: "Europe/Kyiv",
      minute: "2-digit",
    }).format(new Date())
  );
  const shouldStartForecast = [0, 29, 30, 59].includes(kyivMinute);

  const forecastTask = shouldStartForecast
    ? startWorker("forecast", 55_000)
    : Promise.resolve();
  const fullTask = startWorker("full", 65_000);
  waitUntil(Promise.all([forecastTask, fullTask]));

  return res.status(202).json({
    ok: true,
    accepted: true,
    forecastScheduled: shouldStartForecast,
    tasks: shouldStartForecast
      ? ["half_hour_forecast", "full_scheduler"]
      : ["full_scheduler"],
    message: "Forecast boundary dispatch and background scheduler accepted.",
  });
}
