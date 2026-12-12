import { test } from "node:test";
import assert from "node:assert/strict";
import { dispatch } from "./index.js";

const env = { REPO: "me/repo", GITHUB_TOKEN: "tok" };
const reply = (status, text = "") => async () => ({ status, text: async () => text });

test("posts a workflow_dispatch on main with the token", async () => {
  let call;
  await dispatch(env, async (url, init) => { call = { url, init }; return reply(204)(); });
  assert.equal(call.url, "https://api.github.com/repos/me/repo/actions/workflows/daily.yml/dispatches");
  assert.equal(call.init.method, "POST");
  assert.equal(call.init.headers.Authorization, "Bearer tok");
  assert.ok(call.init.headers["User-Agent"]);
  assert.deepEqual(JSON.parse(call.init.body), { ref: "main" });
});

test("throws when GitHub refuses the dispatch", async () => {
  await assert.rejects(dispatch(env, reply(401, "Bad credentials")), /401 Bad credentials/);
});

test("throws without calling GitHub when the token secret is missing", async () => {
  await assert.rejects(dispatch({ REPO: "me/repo" }, () => assert.fail("fetched")), /GITHUB_TOKEN/);
});
