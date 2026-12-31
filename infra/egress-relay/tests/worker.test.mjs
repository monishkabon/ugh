import test from "node:test";
import assert from "node:assert/strict";

import worker from "../src/index.js";

const TEST_SECRET = "test-relay-secret-9f8e7d6c5b4a";
const TEST_ENV = { RELAY_SECRET: TEST_SECRET, UPSTREAM_TIMEOUT_MS: "5000" };

function buildRelayRequest(targetUrl, { method = "GET", headers = {}, rawQuery = null } = {}) {
  const query = rawQuery !== null ? rawQuery : `?url=${encodeURIComponent(targetUrl)}`;
  return new Request(`https://relay.example.workers.dev/${query}`, {
    method,
    headers,
  });
}

async function withMockFetch(mockImpl, fn) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = mockImpl;
  try {
    return await fn();
  } finally {
    globalThis.fetch = originalFetch;
  }
}

test("rejects missing or invalid X-Relay-Key with 401 before upstream fetch", async () => {
  let called = false;
  await withMockFetch(
    async () => {
      called = true;
      return new Response("should not run");
    },
    async () => {
      const reqMissing = buildRelayRequest("https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ");
      const resMissing = await worker.fetch(reqMissing, TEST_ENV);
      assert.equal(resMissing.status, 401);
      assert.equal(resMissing.headers.get("X-Relay-Mode"), "cf-worker");
      assert.equal(resMissing.headers.get("X-Relay-Error"), "auth_error");
      assert.equal(resMissing.headers.get("X-Relay-Upstream-Status"), null);

      const reqWrong = buildRelayRequest("https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ", {
        headers: { "X-Relay-Key": "wrong-key" },
      });
      const resWrong = await worker.fetch(reqWrong, TEST_ENV);
      assert.equal(resWrong.status, 401);
      assert.equal(resWrong.headers.get("X-Relay-Error"), "auth_error");

      const resNoServerSecret = await worker.fetch(reqWrong, { RELAY_SECRET: "" });
      assert.equal(resNoServerSecret.status, 401);
    },
  );
  assert.equal(called, false);
});

test("rejects non-GET methods with 405 before upstream fetch", async () => {
  let called = false;
  await withMockFetch(
    async () => {
      called = true;
      return new Response("nope");
    },
    async () => {
      for (const method of ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"]) {
        const req = buildRelayRequest("https://www.topjobs.lk/", {
          method,
          headers: { "X-Relay-Key": TEST_SECRET },
        });
        const res = await worker.fetch(req, TEST_ENV);
        assert.equal(res.status, 405);
        assert.equal(res.headers.get("X-Relay-Mode"), "cf-worker");
        assert.equal(res.headers.get("X-Relay-Error"), "method_not_allowed");
      }
    },
  );
  assert.equal(called, false);
});

test("rejects malformed URLs, missing url, duplicate url, and extra query params with 400", async () => {
  let called = false;
  await withMockFetch(
    async () => {
      called = true;
      return new Response("nope");
    },
    async () => {
      const badQueries = [
        "",
        "?foo=bar",
        "?url=not-a-valid-url",
        `?url=${encodeURIComponent("https://www.topjobs.lk/")}&extra=1`,
        `?url=${encodeURIComponent("https://www.topjobs.lk/")}&url=${encodeURIComponent("https://xpress.jobs/")}`,
      ];
      for (const rawQuery of badQueries) {
        const req = buildRelayRequest("", {
          rawQuery,
          headers: { "X-Relay-Key": TEST_SECRET },
        });
        const res = await worker.fetch(req, TEST_ENV);
        assert.equal(res.status, 400, `expected 400 for query ${rawQuery}`);
        assert.equal(res.headers.get("X-Relay-Mode"), "cf-worker");
        assert.equal(res.headers.get("X-Relay-Error"), "bad_request");
        assert.equal(res.headers.get("X-Relay-Upstream-Status"), null);
      }
    },
  );
  assert.equal(called, false);
});

test("rejects disallowed hosts, schemes, ports, userinfo, IP literals, and lookalikes with 403", async () => {
  let called = false;
  const blockedUrls = [
    "https://example.com/",
    "http://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ",
    "https://169.254.169.254/latest/meta-data/",
    "https://127.0.0.1/",
    "https://user:pass@www.topjobs.lk/",
    "https://user@xpress.jobs/api/jobs/searchJobs",
    "https://www.topjobs.lk:8443/",
    "https://www.topjobs.lk:443/",
    "https://www.topjobs.lk.evil.com/",
    "https://topjobs.lk/",
    "https://api.xpress.jobs/",
    "ftp://www.topjobs.lk/",
  ];

  await withMockFetch(
    async () => {
      called = true;
      return new Response("nope");
    },
    async () => {
      for (const target of blockedUrls) {
        const req = buildRelayRequest(target, {
          headers: { "X-Relay-Key": TEST_SECRET },
        });
        const res = await worker.fetch(req, TEST_ENV);
        assert.equal(res.status, 403, `expected 403 for ${target}`);
        assert.equal(res.headers.get("X-Relay-Mode"), "cf-worker");
        assert.equal(res.headers.get("X-Relay-Error"), "target_rejected");
        assert.equal(res.headers.get("X-Relay-Upstream-Status"), null);
      }
    },
  );
  assert.equal(called, false);
});

test("forwards valid GET with preserved +/%20 query strings, header hygiene, and response telemetry", async () => {
  const captured = [];
  const target =
    "https://xpress.jobs/api/jobs/searchJobs?page=1&pageSize=100&keyword=entry+level&label=a%20b&sortBy=SortedCreateDate+DESC";

  await withMockFetch(
    async (url, init) => {
      captured.push({ url, init });
      return new Response(JSON.stringify([{ jobId: 42 }]), {
        status: 200,
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          Server: "nginx/1.18.0 (Ubuntu)",
          "CF-Ray": "8ab123-SIN",
          "Retry-After": "12",
          "Set-Cookie": "sid=should-not-pass",
        },
      });
    },
    async () => {
      const req = buildRelayRequest(target, {
        headers: {
          "X-Relay-Key": TEST_SECRET,
          Accept: "application/json, text/plain, */*",
          "Accept-Language": "en-US,en;q=0.9",
          Cookie: "client-cookie=secret",
          Authorization: "Bearer client-token",
          Connection: "keep-alive",
          "X-Forwarded-For": "1.2.3.4",
        },
      });
      const res = await worker.fetch(req, TEST_ENV);
      assert.equal(res.status, 200);
      assert.equal(res.headers.get("X-Relay-Mode"), "cf-worker");
      assert.equal(res.headers.get("X-Relay-Upstream-Status"), "200");
      assert.equal(res.headers.get("X-Relay-Error"), null);
      assert.ok(Number(res.headers.get("X-Relay-Elapsed-Ms")) >= 0);
      assert.equal(res.headers.get("server"), "nginx/1.18.0 (Ubuntu)");
      assert.equal(res.headers.get("content-type"), "application/json; charset=utf-8");
      assert.equal(res.headers.get("cf-ray"), "8ab123-SIN");
      assert.equal(res.headers.get("retry-after"), "12");
      assert.equal(res.headers.get("set-cookie"), null);
      assert.deepEqual(await res.json(), [{ jobId: 42 }]);
    },
  );

  assert.equal(captured.length, 1);
  assert.equal(captured[0].url, target);
  assert.equal(captured[0].init.method, "GET");
  assert.equal(captured[0].init.redirect, "manual");
  const outHeaders = new Headers(captured[0].init.headers);
  assert.equal(outHeaders.get("x-relay-key"), null);
  assert.equal(outHeaders.get("cookie"), null);
  assert.equal(outHeaders.get("authorization"), null);
  assert.equal(outHeaders.get("connection"), null);
  assert.equal(outHeaders.get("x-forwarded-for"), null);
  assert.equal(outHeaders.get("accept"), "application/json, text/plain, */*");
  assert.equal(outHeaders.get("accept-language"), "en-US,en;q=0.9");
  assert.equal(outHeaders.get("referer"), "https://xpress.jobs/");
  assert.match(outHeaders.get("user-agent"), /Mozilla\/5\.0/);
});

test("preserves raw non-UTF-8 and binary response bytes intact", async () => {
  const rawBytes = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0xff, 0xfe, 0x93, 0x00, 0x41]);
  const target = "https://www.topjobs.lk/employer/JobAdvertismentServlet?ac=1&jc=2&ec=3";

  await withMockFetch(
    async () =>
      new Response(rawBytes, {
        status: 200,
        headers: {
          "Content-Type": "text/html; charset=ISO-8859-1",
          Server: "Apache",
        },
      }),
    async () => {
      const req = buildRelayRequest(target, { headers: { "X-Relay-Key": TEST_SECRET } });
      const res = await worker.fetch(req, TEST_ENV);
      assert.equal(res.status, 200);
      assert.equal(res.headers.get("content-type"), "text/html; charset=ISO-8859-1");
      assert.equal(res.headers.get("X-Relay-Upstream-Status"), "200");
      const received = new Uint8Array(await res.arrayBuffer());
      assert.deepEqual(received, rawBytes);
    },
  );
});

test("relays upstream 403 aws_elb_waf with X-Relay-Upstream-Status preserved", async () => {
  const target = "https://xpress.jobs/api/jobs/organizationJobs?page=1&organizationId=1379";

  await withMockFetch(
    async () =>
      new Response("<html><h1>403 Forbidden</h1></html>", {
        status: 403,
        headers: {
          Server: "awselb/2.0",
          "Content-Type": "text/html",
        },
      }),
    async () => {
      const req = buildRelayRequest(target, { headers: { "X-Relay-Key": TEST_SECRET } });
      const res = await worker.fetch(req, TEST_ENV);
      assert.equal(res.status, 403);
      assert.equal(res.headers.get("X-Relay-Mode"), "cf-worker");
      assert.equal(res.headers.get("X-Relay-Upstream-Status"), "403");
      assert.equal(res.headers.get("X-Relay-Error"), null);
      assert.equal(res.headers.get("server"), "awselb/2.0");
    },
  );
});

test("blocks open redirects escaping allowlist and follows bounded allowlisted hops", async () => {
  let calls = [];
  await withMockFetch(
    async (url, init) => {
      calls.push({ url, headers: new Headers(init.headers) });
      if (calls.length === 1) {
        return new Response(null, {
          status: 302,
          headers: { Location: "https://169.254.169.254/latest/meta-data/" },
        });
      }
      return new Response("should never fetch disallowed redirect");
    },
    async () => {
      const req = buildRelayRequest("https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ", {
        headers: { "X-Relay-Key": TEST_SECRET },
      });
      const res = await worker.fetch(req, TEST_ENV);
      assert.equal(res.status, 403);
      assert.equal(res.headers.get("X-Relay-Error"), "target_rejected");
      assert.equal(res.headers.get("X-Relay-Upstream-Status"), null);
    },
  );
  assert.equal(calls.length, 1);

  calls = [];
  await withMockFetch(
    async (url, init) => {
      calls.push({ url, headers: new Headers(init.headers) });
      if (calls.length === 1) {
        return new Response(null, {
          status: 302,
          headers: { Location: "/applicant/vacancybyfunctionalarea.jsp?FA=HNS" },
        });
      }
      return new Response("<html>ok</html>", {
        status: 200,
        headers: { "Content-Type": "text/html", Server: "Apache" },
      });
    },
    async () => {
      const req = buildRelayRequest("https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ", {
        headers: { "X-Relay-Key": TEST_SECRET },
      });
      const res = await worker.fetch(req, TEST_ENV);
      assert.equal(res.status, 200);
      assert.equal(res.headers.get("X-Relay-Upstream-Status"), "200");
      assert.equal(await res.text(), "<html>ok</html>");
    },
  );
  assert.equal(calls.length, 2);
  assert.equal(calls[1].url, "https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=HNS");
  assert.equal(calls[1].headers.get("x-relay-key"), null);
});

test("returns 524 with X-Relay-Error: upstream_timeout when upstream aborts/times out", async () => {
  await withMockFetch(
    async (_url, init) =>
      new Promise((_resolve, reject) => {
        init.signal.addEventListener("abort", () => {
          const err = new Error("The operation was aborted");
          err.name = "AbortError";
          reject(err);
        });
      }),
    async () => {
      const req = buildRelayRequest("https://www.topjobs.lk/applicant/vacancybyfunctionalarea.jsp?FA=SDQ", {
        headers: { "X-Relay-Key": TEST_SECRET },
      });
      const res = await worker.fetch(req, { RELAY_SECRET: TEST_SECRET, UPSTREAM_TIMEOUT_MS: "25" });
      assert.equal(res.status, 524);
      assert.equal(res.headers.get("X-Relay-Mode"), "cf-worker");
      assert.equal(res.headers.get("X-Relay-Error"), "upstream_timeout");
      assert.equal(res.headers.get("X-Relay-Upstream-Status"), null);
    },
  );
});
