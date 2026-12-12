// Cloudflare Worker: start the daily card workflow on time. GitHub's own cron runs hours late.
const API = "https://api.github.com/repos/{repo}/actions/workflows/daily.yml/dispatches";

export async function dispatch(env, fetchFn = fetch) {
  if (!env.GITHUB_TOKEN) throw new Error("missing GITHUB_TOKEN secret: run `npx wrangler secret put GITHUB_TOKEN`");
  const res = await fetchFn(API.replace("{repo}", env.REPO), {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "layoff-lottery-trigger", // GitHub rejects requests without one
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({ ref: "main" }),
  });
  // throwing marks the cron run as failed in the Cloudflare dashboard; GitHub's cron still catches up later
  if (res.status !== 204) throw new Error(`dispatch failed: ${res.status} ${(await res.text()).slice(0, 300)}`);
}

export default {
  async scheduled(_event, env) {
    await dispatch(env);
  },
};
