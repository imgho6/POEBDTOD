export default async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");
  res.setHeader("Link", "</api/telegram-cron>; rel=\"successor-version\"");
  return res.status(410).json({
    ok: false,
    error: "github_actions_dispatch_removed",
    replacement: "/api/telegram-cron",
    method: "POST",
    authorization: "Bearer CRON_SECRET",
  });
}
